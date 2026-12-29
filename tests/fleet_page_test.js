// The fleet page and the full-screen terminal, run in a real browser against a
// console that is not there: every request is answered from this file, so an
// answer can be refused, malformed, or held back until the operator has moved
// on to another machine. Nothing here reaches a network.
//
//   node fleet_page_test.js <directory of page assets> [scenario ...]
//
// One JSON line per scenario: {"name", "ok", "error"}.
const fs = require("fs");
const path = require("path");
const {chromium} = require(process.env.NMESH_PLAYWRIGHT || "playwright");

const ROOT = process.argv[2];
const ONLY = process.argv.slice(3);
const HOST = "http://console.invalid";
const ME = "0".repeat(40), A = "a".repeat(40), B = "b".repeat(40), C = "c".repeat(40);
const CAPS = ["full", "status", "update", "shell", "docker", "scan", "provision"];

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
  held.wait = new Promise((resolve) => { held.open = () => { held.opened = true; resolve(); }; });
  return held;
}
const machine = (id, label, extra) => Object.assign({id, label, pseudo:"", caps:CAPS.slice(),
  allows:CAPS.slice(), status:null, update_stacks:[]}, extra || {});
const refuse = (error, status) => ({status: status || 400, body: {ok:false, error}});

// The console, as far as a page can tell. `on[path]` replaces one answer.
class Console {
  constructor(){
    this.calls = [];
    this.on = {};
    this.state = {me:ME, log_seq:1, log:[], managed:[machine(A, "alpha"), machine(B, "beta")],
      pending_in:[], pending_out:[], operators:[], jobs:[], scans:{}, groups:[], passwords:[],
      updates:{}, capabilities: CAPS.map((name) => ({name, description:name + " it"}))};
    this.shells = {};
    this.parked = gate();
  }
  sent(path, node){
    return this.calls.filter((call) => call.path === path && call.method === "POST" &&
      (node === undefined || call.body.node === node));
  }
  typed(node){
    return this.sent("/api/fleet/input", node)
      .map((call) => Buffer.from(call.body.data, "base64").toString()).join("");
  }
  async answer(call){
    if(this.on[call.path]){
      const said = await this.on[call.path](call);
      if(said !== undefined) return said.body !== undefined && said.status ? said
        : {status:200, body:said};
    }
    if(call.path === "/api/fleet/state") return {status:200, body:this.state};
    if(call.path === "/api/fleet/keys") return {status:200, body:{keys:[]}};
    if(call.path === "/api/fleet/logs") return {status:200, body:{lines:[]}};
    if(call.path === "/api/fleet/docker") return {status:200, body:docker(call.body)};
    if(call.path === "/api/fleet/files")
      return {status:200, body:{path:"/home/" + call.query.node.slice(0, 1), parent:"/home",
        writable:true, truncated:0,
        entries:[{name:"notes-" + call.query.node.slice(0, 1), kind:"file", size:1}]}};
    if(call.path === "/api/fleet/shell") return this.shell(call);
    if(call.path === "/api/fleet/close"){
      const held = this.shells[call.body.sid];
      if(held){ held.open = false; held.ended.open(); }
      return {status:200, body:{ok:true}};
    }
    if(call.path.startsWith("/api/fleet/")) return {status:200, body:{ok:true}};
    return {status:404, body:{error:"not found"}};
  }
  // `rid` is "r-<node letter>", `sid` is "s-<node letter>-<count>".
  async shell(call){
    if(call.method === "POST"){
      const letter = call.body.node.slice(0, 1);
      const sid = "s-" + letter + "-" + (Object.keys(this.shells).length + 1);
      this.shells[sid] = {sid, node:call.body.node, rid:"r-" + sid, open:true, ended:gate()};
      return {status:200, body:{rid:"r-" + sid}};
    }
    const rows = Object.values(this.shells);
    const held = call.query.sid ? this.shells[call.query.sid]
      : call.query.rid ? rows.find((row) => row.rid === call.query.rid)
      : rows.filter((row) => row.node === call.query.node && row.open).pop();
    if(!held) return {status:404, body:{error:"no such session"}};
    if(call.query.sid) await Promise.race([held.ended.wait, this.parked.wait]);
    return {status:200, body:{sid:held.sid, seq:0, open:held.open, data:"", status:0}};
  }
}
// What docker says on each machine. `web` is on both, `only-<x>` on one.
function docker(body){
  const x = body.node.slice(0, 1);
  const service = (stack) => ({service:"srv", name:stack + "-srv", image:"img:1",
    container:"c-" + x + "-" + stack, state:"running", status:"Up"});
  const stack = (name) => ({name, owner:"compose", total:1, running:1, files:["f"],
    files_ok:true, why:"pulls", services:[service(name)]});
  switch(body.op){
    case "overview": return {info:{engine:true, version:"27-" + x, compose:"2",
      running:2, containers:2, stacks:2, portainer:{}}};
    case "stacks": return {items:[stack("web"), stack("only-" + x)], info:{}};
    case "containers": return {items:[{id:"c-" + x + "-web", name:"ct-" + x, image:"img:1",
      image_id:"i", project:"", state:"running", ports:[]}]};
    case "images": return {items:[{id:"i", tags:["img:" + x], size:10, created:1}]};
    case "volumes": return {items:[{name:"vol-" + x, driver:"local"}]};
    case "networks": return {items:[{name:"net-" + x, driver:"bridge", subnet:"", attached:1}]};
    case "stats": return {info:{}};
    case "check": return {info:{containers:{["c-" + x + "-web"]:"outdated"}, images:{}}};
    default: return {info:{}};
  }
}

// ---- driving the page --------------------------------------------------------
async function open(browser, server, where){
  const page = await browser.newPage();
  page.setDefaultTimeout(4000);
  page.errors = [];
  page.on("pageerror", (error) => page.errors.push(String(error)));
  await page.route("**/*", async (route) => {
    const request = route.request(), url = new URL(request.url());
    if(url.origin !== HOST) return route.abort();
    const files = {"/fleet":"fleet.html", "/term":"term.html"};
    const name = files[url.pathname] || url.pathname.slice(1);
    if(!url.pathname.startsWith("/api/")){
      const file = path.join(ROOT, path.basename(name));
      if(!fs.existsSync(file)) return route.fulfill({status:404, body:""});
      const type = {".html":"text/html", ".js":"text/javascript", ".css":"text/css"}[path.extname(file)];
      return route.fulfill({status:200, contentType:type, body:fs.readFileSync(file, "utf8")});
    }
    const call = {path:url.pathname, method:request.method(),
      query:Object.fromEntries(url.searchParams), body:request.postDataJSON() || {}};
    server.calls.push(call);
    const said = await server.answer(call);
    await route.fulfill({status:said.status, contentType:"application/json",
      body:JSON.stringify(said.body)}).catch(() => {});
  });
  await page.goto(HOST + where);
  if(where.startsWith("/fleet"))
    await page.waitForFunction(() => document.querySelector("#me").textContent !== "");
  else
    await page.waitForFunction(() => document.querySelector("#node").options.length > 0);
  await pause(100);
  return page;
}
// What a card keeps folded: opened by its key, so a test reads as a person clicks.
const unfold = (page, key) => page.evaluate((wanted) => {
  const held = document.querySelector('[data-fold="' + wanted + '"]');
  if(held && !held.open) held.querySelector("summary").click();
}, key);
const customise = (page, box) => page.evaluate((id) => {
  document.querySelector(id + " details.fold").open = true;
}, box);
const text = (page, selector) => page.locator(selector).innerText();
const toasts = (page) => page.locator("#toasts").innerText();
const asking = (page) => page.evaluate(() => {
  const dialog = document.querySelector("#confirm-dialog");
  return !!(dialog && dialog.open);
});
const poll = (page) => page.evaluate(() => (typeof poll === "function" ? poll() : null));
const pick = (page, selector, value) => page.selectOption(selector, value);
const chosen = (page, selector) => page.locator(selector).inputValue();

// ---- B1: what is granted is what is ticked, and success is the server's word --
const REQUEST = {id:C, label:"gamma", caps:["status", "shell"], have:[], at:1};
scenarios.approve_with_nothing_ticked_cannot_be_sent = async (browser, server) => {
  server.state.pending_in = [REQUEST];
  const page = await open(browser, server, "/fleet#access");
  await page.click('[data-approve]');
  check(await page.isEnabled("#ap-ok"), "granting what is ticked must be possible");
  await customise(page, "#ap-caps");
  for(const box of await page.locator('#ap-caps input[type="checkbox"]').all()) await box.uncheck();
  check(await page.isDisabled("#ap-ok"), "granting nothing must not be offered");
  await page.locator('#ap-caps input[type="checkbox"]').first().check();
  check(await page.isEnabled("#ap-ok"), "ticking one offers it again");
  await page.click("#ap-ok");
  await until("the grant", async () => server.sent("/api/fleet/approve").length);
  check(JSON.stringify(server.sent("/api/fleet/approve")[0].body.caps) === '["status"]',
        "what is sent is what is ticked");
  await until("the success", () => toasts(page), (seen) => seen.includes("Access granted"));
};
for(const [name, said] of [["", refuse("that request has expired")],
                           ["_with_a_200", {ok:false, error:"that request has expired"}]])
  scenarios["approve_refused" + name + "_is_not_success"] = async (browser, server) => {
    server.state.pending_in = [REQUEST];
    server.on["/api/fleet/approve"] = () => said;
    const page = await open(browser, server, "/fleet#access");
    await page.click('[data-approve]');
    await page.click("#ap-ok");
    await until("the reason", () => text(page, "#modal"),
                (seen) => seen.includes("that request has expired"));
    check(!(await toasts(page)).includes("Access granted"), "a refusal was announced as granted");
  };
scenarios.deny_and_revoke_refused_are_not_success = async (browser, server) => {
  server.state.pending_in = [REQUEST];
  server.on["/api/fleet/deny"] = () => refuse("deny said no");
  server.on["/api/fleet/revoke"] = () => refuse("revoke said no", 404);
  const page = await open(browser, server, "/fleet#access");
  await page.click("[data-deny]");
  await page.click("#confirm-ok");
  await until("the reason", () => toasts(page), (seen) => seen.includes("deny said no"));
  await page.evaluate(() => ROUTER.go("nodes"));
  await unfold(page, "machine " + A);
  await page.click('#nodes [data-revoke="' + A + '"]');
  await until("a question", () => asking(page));
  check((await text(page, "#confirm-dialog")).includes("alpha"), "it names the machine");
  await page.click("#confirm-ok");
  const seen = await until("the reason", () => toasts(page), (all) => all.includes("revoke said no"));
  check(!seen.includes("Request denied") && !seen.includes("was cut off"),
        "a refusal was announced as done", seen);
};
scenarios.operator_rights_cannot_be_applied_empty = async (browser, server) => {
  server.state.operators = [{id:C, label:"gamma", caps:["status", "shell"]}];
  const page = await open(browser, server, "/fleet#access");
  await page.click('#operators [data-operator="' + C + '"]');
  await customise(page, "#op-caps");
  await page.locator('#op-caps input[value="shell"]').uncheck();
  await poll(page);
  check(!(await page.isChecked('#op-caps input[value="shell"]')), "a poll undid the edit");
  check(await page.isEnabled("#op-ok"), "one right left can be applied");
  await page.locator('#op-caps input[value="status"]').uncheck();
  check(await page.isDisabled("#op-ok"), "applying no right at all must not be offered");
  await poll(page);
  check(await page.isDisabled("#op-ok"), "a poll offered it again");
  server.on["/api/fleet/caps-set"] = () => refuse("not that one");
  await page.locator('#op-caps input[value="status"]').check();
  await page.click("#op-ok");
  await until("the reason", () => text(page, "#op-msg"), (seen) => seen.includes("not that one"));
};
const HOSTS = {hosts:[{ip:"192.0.2.7", port:22, banner:"SSH-2.0", 
  keys:[{type:"ssh-ed25519", line:"ssh-ed25519 AAAA", fingerprint:"SHA256:one"}]}], networks:[], keys:[]};
scenarios.deploy_with_no_capability_cannot_be_sent = async (browser, server) => {
  server.on["/api/fleet/scan"] = () => HOSTS;
  const page = await open(browser, server, "/fleet#deploy");
  await page.click("#scan-btn");
  await page.locator("[data-host]").check();
  check(await page.isEnabled("#deploy-btn"), "a picked host with a right can be deployed to");
  await customise(page, "#deploy-caps");
  for(const box of await page.locator('#deploy-caps input[type="checkbox"]:checked').all()) await box.uncheck();
  check(await page.isDisabled("#deploy-btn"), "a machine that grants nothing must not be offered");
};
// ---- B9: the last right --------------------------------------------------------
scenarios.the_last_right_asks_first = async (browser, server) => {
  server.state.managed[0].caps = ["status", "shell"];
  const page = await open(browser, server, "/fleet");
  await page.click('[data-rights="' + A + '"]');
  await customise(page, "#rt-caps");
  await page.locator('#rt-caps input[value="shell"]').uncheck();
  await page.locator('#rt-caps input[value="status"]').uncheck();
  await page.click("#rt-ok");
  await until("a confirmation", () => asking(page));
  check((await text(page, "#confirm-dialog")).includes("alpha"), "it names the machine");
  await page.click("#confirm-cancel");
  await pause(100);
  check(!server.sent("/api/fleet/caps-drop").length, "cancelling dropped the right");
  await page.click("#rt-ok");
  await until("a confirmation", () => asking(page));
  await page.click("#confirm-ok");
  await until("the drop", async () => server.sent("/api/fleet/caps-drop", A).length);
};
scenarios.a_right_that_is_not_the_last_does_not_ask = async (browser, server) => {
  server.state.managed[0].caps = ["status", "shell"];
  server.on["/api/fleet/caps-drop"] = () => refuse("still in use");
  const page = await open(browser, server, "/fleet");
  await page.click('[data-rights="' + A + '"]');
  await customise(page, "#rt-caps");
  await page.locator('#rt-caps input[value="shell"]').uncheck();
  await page.click("#rt-ok");
  await until("the reason", () => text(page, "#modal"), (seen) => seen.includes("still in use"));
  check(!(await toasts(page)).includes("Rights given up"), "a refusal was announced as done");
};

// ---- the one drawing handed ready-made --------------------------------------------
const SVG = (inside, more) => '<svg xmlns="http://www.w3.org/2000/svg" width="6" height="6" ' +
  'viewBox="0 0 6 6" role="img" aria-label="QR code"' + (more || "") + ">" +
  '<rect width="6" height="6" fill="#ffffff"/>' + inside + "</svg>";
scenarios.an_invitation_draws_squares_and_nothing_else = async (browser, server) => {
  let picture = SVG('<rect x="1" y="1" width="1" height="1" fill="#000000"/>');
  server.on["/api/fleet/invite"] = () => ({form:"short", text:"the-code", qr_svg:picture});
  server.state.managed[0].allows.push("invite");
  const page = await open(browser, server, "/fleet");
  const drawn = async () => {
    await unfold(page, "machine " + A);
    await page.click('[data-invite="' + A + '"]');
    await page.click("#inv-go");
    await until("the code", () => text(page, "#inv-out"), (seen) => seen.includes("the-code"));
    const count = await page.locator("#inv-out svg").count();
    await page.click("#modal-close");
    return count;
  };
  check(await drawn() === 1, "a QR is drawn");
  for(const bad of [SVG('<a href="http://192.0.2.1/"><rect width="6" height="6"/></a>'),
                    SVG("", ' style="position:fixed"'), SVG("") + "<form></form>", {}]){
    picture = bad;
    check(await drawn() === 0, "something else was drawn", bad);
  }
};

scenarios.an_invitation_that_could_not_be_made_says_why_in_this_pages_words = async (browser, server) => {
  server.on["/api/fleet/invite"] = () => ({error:"in the node's words", code:"not_allowed", why:"not_allowed"});
  server.state.managed[0].allows.push("invite");
  const page = await open(browser, server, "/fleet");
  await unfold(page, "machine " + A);
  await page.click('[data-invite="' + A + '"]');
  await page.click("#inv-go");
  const seen = await until("the reason", () => text(page, "#inv-msg"), (said) => said.includes("may not invite"));
  check(seen.includes("alpha") && !/node's words|not_allowed/.test(seen), "not in this page's words", seen);
};

// ---- B5: a refusal is not "running" --------------------------------------------
for(const from of [ME, A])
  scenarios["scan_refused_" + (from === ME ? "here" : "remotely")] = async (browser, server) => {
    server.on["/api/fleet/scan"] = () => refuse("that subnet is too large");
    const page = await open(browser, server, "/fleet#deploy");
    await pick(page, "#scan-from", from);
    await page.click("#scan-btn");
    const seen = await until("the reason", () => text(page, "#scan-note"),
                             (note) => note.includes("that subnet is too large"));
    check(!/searching/i.test(seen), "a refused scan reads as running", seen);
  };
scenarios.scan_refused_by_the_far_node_says_so = async (browser, server) => {
  server.on["/api/fleet/scan"] = () => ({rid:"scan-1"});
  const page = await open(browser, server, "/fleet#deploy");
  await pick(page, "#scan-from", A);
  await page.click("#scan-btn");
  await until("running", () => text(page, "#scan-note"), (seen) => /searching/i.test(seen));
  server.state.jobs = [{rid:"scan-1", kind:"scan", node:A, state:"refused", detail:"no scan right", at:2}];
  await poll(page);
  const seen = await text(page, "#scan-note");
  check(seen.includes("no scan right") && !/searching/i.test(seen), "the refusal is said", seen);
};
scenarios.scan_answer_for_another_machine_is_not_shown = async (browser, server) => {
  const held = gate();
  server.on["/api/fleet/scan"] = async () => { await held.wait; return HOSTS; };
  const page = await open(browser, server, "/fleet#deploy");
  await page.click("#scan-btn");
  await pick(page, "#scan-from", B);
  held.open();
  await until("the scan ended", () => page.isEnabled("#scan-btn"));
  check(await page.locator("[data-host]").count() === 0, "one machine's hosts under another");
};
scenarios.a_malformed_scan_costs_only_its_own_rows = async (browser, server) => {
  server.on["/api/fleet/scan"] = () => ({networks:"no", rejected:7, keys:[],
    hosts:[null, 5, {ip:"192.0.2.8", keys:"no"}].concat(HOSTS.hosts)});
  const page = await open(browser, server, "/fleet#deploy");
  await page.click("#scan-btn");
  await until("the hosts", () => text(page, "#hosts"), (seen) => seen.includes("192.0.2.7"));
  check(await page.locator("[data-host]").count() === 2, "the two that are hosts");
};
// Nothing was installed: the reason in this page's words, and the way on, which
// the operator takes knowingly.
const NOT_LET = {host:"192.0.2.7", ok:false, joins:false, why:"not_allowed",
                 error:"nothing was installed", join_error:"in the node's words"};
async function readyToDeploy(browser, server){
  server.on["/api/fleet/scan"] = () => HOSTS;
  const page = await open(browser, server, "/fleet#deploy");
  await page.click("#scan-btn");
  await page.locator("[data-host]").check();
  await page.fill("#ssh-user", "root"); await page.fill("#ssh-pass", "x");
  return page;
}
// The key it showed is agreed to once, before the first password goes anywhere.
async function deployTo(page){
  await page.click("#deploy-btn");
  await until("the fingerprints", () => asking(page));
  await page.click("#confirm-ok");
}
scenarios.a_deployment_with_no_network_to_join_stops_first = async (browser, server) => {
  server.on["/api/fleet/provision"] = (call) =>
    ({results:[call.body.alone ? {host:"192.0.2.7", ok:true, joins:false} : NOT_LET]});
  const page = await readyToDeploy(browser, server);
  check(!await page.isVisible("#deploy-none"), "nothing to say before it was tried");
  await deployTo(page);
  await page.waitForSelector("#deploy-none", {state:"visible"});
  const seen = await text(page, "#deploy-none");
  check(!/node's words|not_allowed|invite\.why/.test(seen), "not in this page's words", seen);
  check(await page.inputValue("#ssh-pass") === "x", "the password has to be typed again");
  await page.check("#deploy-alone");
  await page.click("#deploy-btn");
  await page.waitForSelector("#deploy-none", {state:"hidden"});
  check(JSON.stringify(server.sent("/api/fleet/provision").map((call) => call.body.alone)) ===
    "[false,true]", "said yes to what nobody ticked");
  check(await page.inputValue("#ssh-pass") === "", "the password stays on the page");
};
scenarios.a_far_deployment_with_no_network_to_join_says_so = async (browser, server) => {
  server.on["/api/fleet/provision"] = () => ({rid:"dep-1"});
  const page = await readyToDeploy(browser, server);
  await deployTo(page);
  await until("sent", () => server.sent("/api/fleet/provision").length, (count) => count === 1);
  server.state.jobs = [{rid:"dep-1", kind:"provision", node:A, state:"failed", why:"failed",
                        detail:"in the node's words", at:2}];
  await poll(page);
  await page.waitForSelector("#deploy-none", {state:"visible"});
  const seen = await text(page, "#deploy-none");
  check(!/node's words|\.why\./.test(seen), "not in this page's words", seen);
};
scenarios.deployment_refused_says_why = async (browser, server) => {
  server.on["/api/fleet/scan"] = () => HOSTS;
  server.on["/api/fleet/provision"] = () => refuse("username required");
  const page = await open(browser, server, "/fleet#deploy");
  await page.click("#scan-btn");
  await page.locator("[data-host]").check();
  await page.fill("#ssh-user", "root"); await page.fill("#ssh-pass", "x");
  await page.click("#deploy-btn");
  await until("the fingerprints", () => asking(page));
  await page.click("#confirm-ok");
  const seen = await until("the reason", () => text(page, "#deploy-state"),
                           (note) => note.includes("username required"));
  check(!/installing/i.test(seen), "a refused deployment reads as running", seen);
};

// ---- B4: docker, one machine at a time -----------------------------------------
async function openDocker(browser, server, sub){
  const page = await open(browser, server, "/fleet");
  await page.evaluate((name) => ROUTER.go("docker", name), sub || "stacks");
  return page;
}
const stacks = (page) => page.locator("#dk-stacks h2").allInnerTexts();
scenarios.docker_late_answer_stays_with_its_machine = async (browser, server) => {
  const held = gate();
  server.on["/api/fleet/docker"] = async ({body}) => {
    if(body.node === A && body.op === "overview") await held.wait;
  };
  const page = await openDocker(browser, server);
  await pick(page, "#dk-node", B);
  await until("the second machine is read without waiting for the first", () => stacks(page),
              (seen) => seen.some((name) => name.includes("only-b")));
  held.open();
  await pause(300);
  await poll(page);
  const seen = await stacks(page);
  check(seen.some((name) => name.includes("only-b")) && !seen.some((name) => name.includes("only-a")),
        "the first machine's stacks under the second", seen);
  check((await text(page, "#dk-summary")).includes("27-b"), "the engine shown is the second's");
};
scenarios.docker_late_lists_stay_with_their_machine = async (browser, server) => {
  const held = gate(), asked = gate();
  server.on["/api/fleet/docker"] = async ({body}) => {
    if(body.node === A && body.op === "stacks"){ asked.open(); await held.wait; }
    if(body.node === B && body.op === "overview") await pause(200);
  };
  const page = await openDocker(browser, server);
  await until("alpha's stacks are asked for", async () => asked.opened);
  await pick(page, "#dk-node", B);
  held.open();
  await pause(80);
  check(!(await stacks(page)).some((name) => name.includes("only-a")), "the first's stacks landed");
  await until("the second is drawn", () => stacks(page),
              (seen) => seen.some((name) => name.includes("only-b")));
  await unfold(page, "stack " + B + " web");
  await page.locator('[data-dk="stack"][data-action="stop"][data-stack="web"]').click();
  await until("a question", () => asking(page));
  const said = await text(page, "#confirm-dialog");
  check(said.includes("beta") && said.includes("web"), "it names the machine and the stack", said);
  await page.click("#confirm-ok");
  await until("the act", async () =>
    server.sent("/api/fleet/docker").filter((call) => call.body.op === "stack").length);
  check(server.sent("/api/fleet/docker").filter((call) => call.body.op === "stack")
    .every((call) => call.body.node === B), "the act went to the machine shown");
};
scenarios.docker_late_check_stays_with_its_machine = async (browser, server) => {
  const held = gate();
  server.on["/api/fleet/docker"] = async ({body}) => {
    if(body.node === A && body.op === "check") await held.wait;
  };
  const page = await openDocker(browser, server);
  await until("alpha", () => stacks(page), (seen) => seen.length === 2);
  await page.click("#dk-check");
  await pick(page, "#dk-node", B);
  await until("beta", () => stacks(page), (seen) => seen.some((name) => name.includes("only-b")));
  held.open();
  await pause(300);
  check(!(await text(page, "#dk-checked")).trim(), "a check of alpha reads as a check of beta");
  check((await text(page, "#dk-summary")).includes("Not checked"), "beta was never checked");
};
scenarios.docker_update_result_stays_with_its_machine = async (browser, server) => {
  const held = gate();
  server.on["/api/fleet/docker"] = async ({body}) => {
    if(body.op === "stack"){ await held.wait; return {info:{through:"compose"}}; }
  };
  const page = await openDocker(browser, server);
  await until("alpha", () => stacks(page), (seen) => seen.length === 2);
  await page.locator('[data-dk="update"][data-stack="web"]').click();
  await page.click("#confirm-ok");
  await until("the update", async () =>
    server.sent("/api/fleet/docker", A).some((call) => call.body.op === "stack"));
  await pick(page, "#dk-node", B);
  await until("beta", () => stacks(page), (seen) => seen.some((name) => name.includes("only-b")));
  held.open();
  await pause(300);
  await poll(page);
  check(!(await text(page, "#dk-stacks")).includes("The stack is up to date"),
        "alpha's result under beta's stack of the same name");
  check((await toasts(page)).includes("alpha"), "a result for another machine names it");
};
scenarios.docker_machine_that_lost_the_right_is_not_acted_on_under_another_name =
  async (browser, server) => {
    const page = await openDocker(browser, server);
    await until("alpha", () => stacks(page), (seen) => seen.some((name) => name.includes("only-a")));
    server.state = Object.assign({}, server.state, {managed:[machine(B, "beta")]});
    await poll(page);
    check(await chosen(page, "#dk-node") === B, "the picker moved on");
    await until("beta", () => stacks(page), (seen) => seen.some((name) => name.includes("only-b")));
  };
scenarios.docker_rows_that_are_not_rows_cost_only_themselves = async (browser, server) => {
  server.on["/api/fleet/docker"] = ({body}) => {
    const x = docker(body);
    if(["stacks", "containers", "images", "volumes", "networks"].includes(body.op))
      return Object.assign(x, {items:[null, 7, {name:{}, id:5, tags:9, ports:3, services:"no",
        files:"no", state:"constructor", owner:[]}].concat(x.items)});
    if(body.op === "stats") return {info:{"c-a-web":{cpu:"x", memory:{}}}};
    if(body.op === "check") return {info:{containers:7}};
  };
  const page = await openDocker(browser, server, "images");
  await until("the good image", () => text(page, "#dk-images"), (seen) => seen.includes("img:a"));
  await page.evaluate(() => ROUTER.go("docker", "storage"));
  await until("the good network", () => text(page, "#dk-networks"), (seen) => seen.includes("net-a"));
  await page.evaluate(() => ROUTER.go("docker", "containers"));
  check((await text(page, "#dk-containers")).includes("ct-a"), "the good container");
  await page.evaluate(() => ROUTER.go("docker", "stacks"));
  check((await stacks(page)).some((name) => name.includes("only-a")), "the good stack");
  await page.click("#dk-check");
  await pause(200);
  check(!page.errors.length, "nothing threw", page.errors);
};

// ---- S59: nothing a machine says becomes markup --------------------------------
const EVIL = '"\'><i class="pwn" onx="1">x</i>';
const evilNetwork = (body) => body.op === "networks"
  ? {items:[{name:"n", driver:"d", subnet:"s", attached:EVIL}]} : undefined;
scenarios.a_network_count_that_is_markup_is_text = async (browser, server) => {
  server.on["/api/fleet/docker"] = ({body}) => evilNetwork(body);
  const page = await openDocker(browser, server, "storage");
  await until("the network", () => text(page, "#dk-networks"), (seen) => seen.includes("n"));
  check(await page.locator(".pwn").count() === 0, "a machine wrote markup into the page");
};
// Every leaf of an answer replaced by markup, one kind of leaf at a time: text
// first, then the numbers too — a field "that looks like a number" is what S59 was.
function poison(value, numbers, keep){
  if(Array.isArray(value)) return value.map((entry) => poison(entry, numbers, keep));
  if(value && typeof value === "object")
    return Object.fromEntries(Object.entries(value).map(([key, entry]) =>
      [key, keep.includes(key) ? entry : poison(entry, numbers, keep)]));
  if(typeof value === "string" || (numbers && typeof value === "number")) return EVIL;
  return value;
}
for(const numbers of [false, true])
  scenarios["nothing_a_machine_says_is_markup_" + (numbers ? "numbers" : "text")] =
    async (browser, server) => {
      const bad = (value, keep) => poison(value, numbers, keep || []);
      const status = {uptime:5, cpu_count:4, load:[1.5], memory:{used:1, total:2},
        disks:[{mount:"/", free:1, total:2}],
        host:{distro:"d", package_manager:"apt", arch:"x", can_update:false}};
      Object.assign(server.state, {
        managed:[machine(A, EVIL, {pseudo:EVIL, status:bad(status), update_stacks:[EVIL],
                                   caps:CAPS.concat([EVIL])})],
        operators:[{id:C, label:EVIL, pseudo:EVIL, caps:["status"]}],
        pending_in:[{id:C, label:EVIL, caps:[EVIL], have:[EVIL], at:1}],
        pending_out:[{id:B, label:EVIL, pseudo:EVIL}],
        passwords:[{node:A, label:EVIL, host:EVIL}],
        groups:[{name:EVIL, nodes:[A]}],
        jobs:[{rid:EVIL, kind:EVIL, node:A, state:EVIL, detail:EVIL, at:2}],
        log:[{at:1, level:EVIL, text:EVIL}],
        updates:{[A]:bad({running:true, total:3, index:1, name:"x", elapsed:4}, numbers ? [] : [])},
        scans:{[ME]:{at:1, hosts:[bad({ip:"i", port:1, banner:"b", keys:[{fingerprint:"f", line:"l"}]})],
                     networks:[bad({scan:"s", cidr:"c", interface:"i", narrowed:true})],
                     rejected:[EVIL], truncated:numbers ? EVIL : 1}},
      });
      server.on["/api/fleet/logs"] = () => ({lines:[bad({at:1, node:A, level:"warn", source:"s",
        message:"m", fields:{said_at:1, other:"o"}})], matched:1, following:[A], defaults:{policy:"always", megabytes:1},
        policies:{[A]:{policy:EVIL, megabytes:1, own:[]}}, status:{nodes:{[A]:{records:EVIL}}, problems:{[A]:EVIL}}});
      server.on["/api/fleet/docker"] = ({body}) => {
        const said = docker(body);
        if(body.op === "overview"){
          said.info.portainer = {server:{id:"i", name:"n", image:"i", edition:"e", state:"s", url:"u"},
            agent:true};
          said.info = Object.assign(bad(said.info, ["portainer"]),
            {engine:true, portainer:bad(said.info.portainer)});
          return said;
        }
        // Ids stay, so that a check and a stats answer still find their row.
        if(body.op === "stats") return {info:{["c-a-web"]:{cpu:numbers ? EVIL : 1.5, memory:EVIL}}};
        if(body.op === "check") return {info:{containers:{"c-a-web":EVIL}, images:{}}};
        return bad(said, ["container", "id"]);
      };
      const page = await open(browser, server, "/fleet");
      const clean = async (where) => check(await page.locator(".pwn").count() === 0, "markup in " + where);
      await clean("nodes");
      for(const tab of ["access", "activity", "deploy", "logs"]){
        await page.evaluate((name) => ROUTER.go(name), tab);
        await pause(120);
        await clean(tab);
      }
      await page.click("#notif-open"); await clean("notifications"); await page.keyboard.press("Escape");
      for(const sub of ["stacks", "containers", "images", "storage", "portainer"]){
        await page.evaluate((name) => ROUTER.go("docker", name), sub);
        await pause(150);
        await clean("docker " + sub);
        check((await page.locator('[data-sub="' + sub + '"]').innerText()).includes("pwn"),
              "the poisoned value never reached docker " + sub);
      }
      await page.evaluate(() => ROUTER.go("docker", "stacks"));
      await page.click("#dk-check");
      await pause(150);
      await clean("the check");
      await page.evaluate(() => document.querySelectorAll("details").forEach((one) => { one.open = true; }));
      await page.locator('[data-dk="update"]').first().click();
      await until("the question", () => asking(page));
      await clean("the update question");
      await page.click("#confirm-cancel");
      for(const dialog of [() => approveDialog("c".repeat(40)), () => operatorDialog("c".repeat(40)),
                           () => addDialog(), () => runDialog(), () => stackDialog(), () => rightsDialog("a".repeat(40)),
                           () => nodeGroupsDialog("a".repeat(40)),
                           () => groupDialog(ST.groups[0].name), () => inviteDialog("a".repeat(40))]){
        await page.evaluate(dialog);
        await clean("a dialog");
        await page.evaluate(() => document.querySelector("#modal").close());
      }
      // The terminal page reads the same machines, and their files.
      server.on["/api/fleet/files"] = () => bad({path:"p", parent:"q", writable:true, truncated:0,
        entries:[{name:"n", kind:"file", size:1, link:true}]});
      const term = await open(browser, server, "/term");
      await term.click("#files-open");
      await until("the row", () => term.locator("#files-list .row").count());
      check(await term.locator(".pwn").count() === 0, "markup in the terminal page");
    };

// ---- S60: one machine's nonsense costs one card ---------------------------------
const NONSENSE = {
  status_numbers:{status:{load:["x"], uptime:{}, memory:5, disks:"no", host:7}},
  status_nested:{status:{load:[null], disks:[7], memory:[], host:null}},
  status_scalar:{status:"broken"},
  the_card:{allows:5, caps:7, update_stacks:3},
};
for(const [name, extra] of Object.entries(NONSENSE))
  scenarios["malformed_" + name + "_costs_only_its_own_card"] = async (browser, server) => {
    server.state.managed = [machine(A, "alpha", extra), machine(B, "beta")];
    server.state.operators = [{id:C, label:"gamma", caps:["status"]}];
    const page = await open(browser, server, "/fleet");
    for(const id of [A, B])
      check(await page.locator('#nodes [data-revoke="' + id + '"]').count() === 1,
            "no way to revoke " + id.slice(0, 1));
    check((await text(page, "#nodes")).includes("alpha"), "the broken card names its machine");
    if(extra.status) check(await page.locator('#nodes [data-rights="' + A + '"]').count() === 1,
                           "a status that cannot be read cost the rest of the card");
    check((await page.locator("#shell-node").textContent()).includes("beta"),
          "the pickers lost the other machine");
    check(await page.locator("#operators article").count() === 1, "what is drawn after it is drawn");
    await unfold(page, "machine " + A);
    await page.click('#nodes [data-revoke="' + A + '"]');
    await page.click("#confirm-ok");
    await until("the revocation", async () => server.sent("/api/fleet/revoke", A).length);
  };
scenarios.malformed_operator_or_request_costs_only_its_own_card = async (browser, server) => {
  server.state.operators = [{id:C, label:"gamma", caps:5}, null, {id:A, label:"alpha", caps:["status"]}];
  server.state.pending_in = [{id:C, caps:9, have:3}, {id:B, label:"beta", caps:["status"], have:[]}];
  server.state.jobs = [null, {rid:"x"}];
  server.state.passwords = 7;
  const page = await open(browser, server, "/fleet#access");
  check(await page.locator('#operators [data-revoke="' + C + '"]').count() === 1, "cut off gamma");
  check(await page.locator('#operators [data-revoke="' + A + '"]').count() === 1, "cut off alpha");
  check(await page.locator('#inbox [data-deny="' + C + '"]').count() === 1, "deny the broken one");
  check(await page.locator('#inbox [data-approve="' + B + '"]').count() === 1, "accept the good one");
  // The first part cannot be drawn at all; every one after it is.
  check((await page.locator("#logs-node").textContent()).includes("beta"), "the page stopped there");
};

// ---- B2: the machine shown is the machine typed into ----------------------------
const PLACES = {
  fleet:{url:"/fleet#shell", node:"#shell-node", open:"#shell-open"},
  term:{url:"/term", node:"#node", open:"#open"},
};
const live = (server, node, page) => until("a live shell", async () =>
  Object.values(server.shells).some((row) => row.node === node && row.open) &&
  await page.evaluate(() => TERM_SESSION && TERM_SESSION.live()));
for(const [where, at] of Object.entries(PLACES)){
  scenarios["shell_shown_is_the_shell_typed_into_" + where] = async (browser, server) => {
    const page = await open(browser, server, at.url);
    await pick(page, at.node, A);
    await page.click(at.open);
    await live(server, A, page);
    check((await page.locator("body").innerText()).includes("Connected to alpha"),
          "the machine connected is named");
    await pick(page, at.node, B);
    await until("a question", () => asking(page));
    check(await chosen(page, at.node) === A, "while asked, the picker says what is connected");
    check((await text(page, "#confirm-dialog")).includes("alpha"), "it names the live one");
    await page.click("#confirm-cancel");
    check(await chosen(page, at.node) === A, "still on alpha, still says alpha");
    await page.click("#term"); await page.keyboard.type("a");
    await until("a key for alpha", async () => server.typed(A), (seen) => seen === "a");
    await pick(page, at.node, B);
    await until("a question", () => asking(page));
    await page.click("#confirm-ok");
    await until("the old session is closed", async () => server.sent("/api/fleet/close", A).length === 1);
    await until("the picker", () => chosen(page, at.node), (seen) => seen === B);
    await page.click("#term"); await page.keyboard.type("b");
    await pause(100);
    check(server.typed(A) === "a" && !server.typed(B), "nothing is typed anywhere between two");
    await page.click(at.open);
    await live(server, B, page);
    await page.keyboard.type("c");
    await until("a key for beta", async () => server.typed(B), (seen) => seen === "c");
    check(server.typed(A) === "a", "alpha got nothing more");
  };
  scenarios["shell_ended_is_not_reopened_under_another_name_" + where] = async (browser, server) => {
    const page = await open(browser, server, at.url);
    await pick(page, at.node, A);
    await page.click(at.open);
    await live(server, A, page);
    const [held] = Object.values(server.shells);
    held.open = false; held.ended.open();
    await until("the end", async () => !(await page.evaluate(() => TERM_SESSION.live())));
    await pick(page, at.node, B);
    await page.click("#term"); await page.keyboard.press("Enter");
    await pause(250);
    check(server.sent("/api/fleet/shell", A).length === 1, "Enter reopened alpha while beta is shown");
  };
}
scenarios.shell_late_output_stays_with_its_session = async (browser, server) => {
  const held = gate();
  server.on["/api/fleet/shell"] = async (call) => {
    if(call.method === "GET" && (call.query.sid || "").startsWith("s-a")){
      await held.wait;
      return {sid:call.query.sid, seq:9, open:true, status:0,
              data:Buffer.from("alpha-says").toString("base64")};
    }
  };
  const page = await open(browser, server, "/fleet");
  await unfold(page, "machine " + A);
  await page.click('[data-shell="' + A + '"]');
  await live(server, A, page);
  await page.evaluate(() => ROUTER.go("nodes"));
  await unfold(page, "machine " + B);
  await page.click('[data-shell="' + B + '"]');
  await page.click("#confirm-ok");
  await until("beta is live without waiting for alpha's read", () =>
    page.evaluate(() => TERM_SESSION.sid), (sid) => String(sid).startsWith("s-b"));
  held.open();
  await pause(200);
  check(!(await page.evaluate(() => TERM_SESSION.term.text())).includes("alpha-says"),
        "alpha's output on beta's screen");
  check((await page.evaluate(() => TERM_SESSION.sid)).startsWith("s-b"), "still beta's session");
  check(await chosen(page, "#shell-node") === B, "and the picker says so");
};
scenarios.shell_unsent_keys_do_not_follow_to_another_machine = async (browser, server) => {
  const held = gate();
  server.on["/api/fleet/input"] = async (call) => {
    if(call.body.node === A) await held.wait;
  };
  const page = await open(browser, server, "/fleet");
  await unfold(page, "machine " + A);
  await page.click('[data-shell="' + A + '"]');
  await live(server, A, page);
  await page.keyboard.type("x");
  await until("the first key is on its way", async () => server.typed(A) === "x");
  await page.keyboard.type("reboot");
  await page.evaluate(() => ROUTER.go("nodes"));
  await unfold(page, "machine " + B);
  await page.click('[data-shell="' + B + '"]');
  await page.click("#confirm-ok");
  await until("beta", () => page.evaluate(() => TERM_SESSION.sid), (sid) => String(sid).startsWith("s-b"));
  held.open();
  await pause(100);
  await page.keyboard.type("y");
  await until("the key", async () => server.typed(B).includes("y"));
  check(server.typed(B) === "y", "keys typed for alpha reached beta", server.typed(B));
};
scenarios.shell_closed_while_opening_leaves_nothing_behind = async (browser, server) => {
  const held = gate();
  server.on["/api/fleet/shell"] = async (call) => {
    if(call.method === "POST" && call.body.node === A) await held.wait;
  };
  const page = await open(browser, server, "/term");
  await pick(page, "#node", A);
  await page.click("#open");
  await until("the ask", async () => server.sent("/api/fleet/shell", A).length);
  await page.evaluate(() => TERM_SESSION.stop());
  held.open();
  await until("the shell nobody is looking at is closed", async () =>
    server.sent("/api/fleet/close", A).length === 1);
  check(!(await page.evaluate(() => TERM_SESSION.live())), "it did not come back to life");
};
scenarios.shell_picker_keeps_a_connected_machine_that_left_the_list = async (browser, server) => {
  const page = await open(browser, server, "/fleet");
  await unfold(page, "machine " + A);
  await page.click('[data-shell="' + A + '"]');
  await live(server, A, page);
  server.state = Object.assign({}, server.state, {managed:[machine(B, "beta")]});
  await poll(page);
  check(await chosen(page, "#shell-node") === A, "the picker names another machine");
  check((await page.locator("#shell-node option:checked").innerText()).includes("alpha"),
        "by its name");
};

// ---- B3: the files are the machine's, and nothing is replaced unasked ------------
scenarios.files_follow_the_machine_shown = async (browser, server) => {
  const held = gate();
  let slow = false;
  server.on["/api/fleet/files"] = async ({query}) => { if(slow && query.node === A) await held.wait; };
  const page = await open(browser, server, "/term");
  await pick(page, "#node", A);
  await page.click("#open");
  await live(server, A, page);
  await page.click("#files-open");
  await until("alpha's files", () => text(page, "#files-dialog"), (seen) =>
    seen.includes("notes-a") && seen.includes("alpha"));
  slow = true;
  await page.evaluate(() => { loadFiles("/slow"); });
  await page.click("#files-close");
  await pick(page, "#node", B);
  await until("a question", () => asking(page));
  await page.click("#confirm-ok");
  await until("the picker", () => chosen(page, "#node"), (seen) => seen === B);
  check(!(await page.locator("#files-list").textContent()).includes("notes-a"), "alpha's files are gone");
  await page.click("#files-open");
  await until("beta's files", () => text(page, "#files-dialog"), (seen) =>
    seen.includes("notes-b") && seen.includes("beta"));
  held.open();
  await pause(200);
  const seen = await text(page, "#files-dialog");
  check(seen.includes("notes-b") && !seen.includes("notes-a"), "a late listing of alpha landed", seen);
  const asked = server.calls.filter((call) => call.path === "/api/fleet/files").pop();
  check(asked.query.node === B && asked.query.path === "", "beta is read from its own start", asked.query);
};
const file = (name) => ({name, mimeType:"text/plain", buffer:Buffer.from("new")});
scenarios.an_upload_over_a_file_asks_first = async (browser, server) => {
  const page = await open(browser, server, "/term");
  await pick(page, "#node", A);
  await page.click("#files-open");
  await until("the files", () => text(page, "#files-list"), (seen) => seen.includes("notes-a"));
  await page.setInputFiles("#files-file", [file("notes-a")]);
  await until("a question", () => asking(page));
  const said = await text(page, "#confirm-dialog");
  check(said.includes("notes-a") && said.includes("alpha"), "it names the file and the machine", said);
  await page.click("#confirm-cancel");
  await pause(150);
  check(!server.sent("/api/fleet/upload").length, "cancelling replaced it");
  await page.setInputFiles("#files-file", [file("notes-a")]);
  await until("a question", () => asking(page));
  await page.click("#confirm-ok");
  await until("the upload", async () => server.sent("/api/fleet/upload", A).length === 1);
  await until("it is over", () => toasts(page), (seen) => seen.includes("sent"));
  await page.setInputFiles("#files-file", [file("fresh")]);
  await until("the upload", async () => server.sent("/api/fleet/upload", A).length === 2);
  check(server.sent("/api/fleet/upload", A).map((call) => call.body.overwrite).join() === "true,false",
        "only what was agreed to may be replaced");
};
// The browser says a dialog closed some time after it did. Said late, it is not an
// answer to the next question, which would stay on screen with a dead button.
scenarios.a_late_close_does_not_answer_the_next_question = async (browser, server) => {
  const page = await open(browser, server, "/term");
  const said = await page.evaluate(async () => {
    const dialog = $("confirm-dialog"), turn = () => new Promise((resolve) => setTimeout(resolve, 60));
    const first = confirmAction({title:"one"});
    dialog.close();
    const second = confirmAction({title:"two"});
    await turn();
    const early = await Promise.race([second, turn().then(() => "still asked")]);
    const open = dialog.open;
    $("confirm-ok").click();
    return [await Promise.race([first, turn().then(() => "lost")]), early, open,
            await Promise.race([second, turn().then(() => "lost")]), dialog.open];
  });
  check(JSON.stringify(said) === JSON.stringify([false, "still asked", true, true, false]), "each its own answer", said);
};
// The machine has the last word: a file put there after the folder was read is
// refused, asked about by name, and sent again only on a yes.
scenarios.an_upload_refused_as_already_there_asks = async (browser, server) => {
  server.on["/api/fleet/upload"] = ({body}) => body.name === "late" && !body.overwrite
    ? {status:502, body:{ok:false, error:"a file with that name is already there", code:"file_exists"}} : undefined;
  const page = await open(browser, server, "/term");
  await pick(page, "#node", A);
  await page.click("#files-open");
  await until("the files", () => text(page, "#files-list"), (seen) => seen.includes("notes-a"));
  const sent = () => server.sent("/api/fleet/upload", A).map((call) => call.body.name + call.body.overwrite).join();
  await page.setInputFiles("#files-file", [file("late"), file("other")]);
  await until("a question", () => asking(page));
  const said = await text(page, "#confirm-dialog");
  check(said.includes("late") && !said.includes("other") && said.includes("alpha"), "the file and the machine", said);
  await page.click("#confirm-cancel");
  await until("the other one", async () => sent(), (seen) => seen === "latefalse,otherfalse");
  await until("it is over", () => toasts(page), (seen) => seen.includes("1 file"));
  await page.setInputFiles("#files-file", [file("late")]);
  await until("a question", () => asking(page));
  await page.click("#confirm-ok");
  await until("it is replaced", async () => sent(), (seen) => seen.endsWith("latefalse,latetrue"));
};
scenarios.an_upload_checks_what_is_there_now = async (browser, server) => {
  let entries = [];
  server.on["/api/fleet/files"] = () => ({path:"/srv", parent:"/", writable:true, truncated:0, entries});
  const page = await open(browser, server, "/term");
  await page.click("#files-open");
  await until("the files", () => text(page, "#files-path"), (seen) => seen.includes("/srv"));
  entries = [{name:"late", kind:"file", size:1}];
  await page.setInputFiles("#files-file", [file("late")]);
  await until("a question about a file that arrived since", () => asking(page));
};
scenarios.an_upload_into_a_cut_listing_asks = async (browser, server) => {
  server.on["/api/fleet/files"] = () => ({path:"/srv", parent:"/", writable:true, truncated:12, entries:[]});
  const page = await open(browser, server, "/term");
  await page.click("#files-open");
  await until("the files", () => text(page, "#files-path"), (seen) => seen.includes("/srv"));
  await page.setInputFiles("#files-file", [file("maybe")]);
  await until("a question: it cannot be known", () => asking(page));
};

// ---- a grant is a level a person can read ---------------------------------------
const ALL = ["status", "logs", "links", "invite", "update", "scan", "provision", "shell", "docker",
  "manage", "govern", "passwordless", "apps", "full"].map((name) => ({name, description:name}));
const ticked = (page, box) => page.evaluate((id) => capsOf(document.querySelector(id)), box);
scenarios.rights_are_three_levels_and_a_warning = async (browser, server) => {
  server.state.capabilities = ALL;
  server.state.managed[0].caps = ["status", "logs", "links"];
  const page = await open(browser, server, "/fleet");
  check((await page.locator("#nodes article").first().innerText()).includes("See"), "the card names the level");
  await page.click('[data-rights="' + A + '"]');
  const level = (name) => page.locator('#rt-caps input[value="' + name + '"][type="radio"]');
  const warned = () => text(page, "#rt-caps .notice").catch(() => "");
  check(await level("see").isChecked(), "what is held is the level shown");
  check(!(await page.locator("#rt-caps .notice").isVisible()), "nothing to warn about");
  await level("maintain").check();
  check((await ticked(page, "#rt-caps")).sort().join() ===
        ["invite", "links", "logs", "manage", "scan", "status", "update"].join(),
        "a level is its rights", await ticked(page, "#rt-caps"));
  await level("full").check();
  check((await ticked(page, "#rt-caps")).join() === "full", "full control is one right");
  check((await warned()).includes("Full control"), "full control warns", await warned());
  await level("see").check();
  for(const [cap, word] of [["shell", "Terminal"], ["docker", "Docker"], ["provision", "Install on others"]]){
    await customise(page, "#rt-caps");
    await page.locator('#rt-caps input[value="' + cap + '"]').check();
    check((await warned()).includes(word), cap + " is full control under another name", await warned());
    check(!(await level("see").isChecked()), "a customised grant is no level");
    await page.locator('#rt-caps input[value="' + cap + '"]').uncheck();
  }
};
scenarios.the_levels_a_console_says_are_the_ones_used = async (browser, server) => {
  server.state.capabilities = ALL;
  server.state.levels = {see:["status"], maintain:["status", "update"], full:7};
  const page = await open(browser, server, "/fleet");
  await page.click('[data-rights="' + A + '"]');
  await page.locator('#rt-caps input[value="maintain"]').check();
  check((await ticked(page, "#rt-caps")).sort().join() === "status,update", "the console's own list");
  await page.locator('#rt-caps input[value="full"][type="radio"]').check();
  check((await ticked(page, "#rt-caps")).join() === "full", "a list that is none is ours");
  // And what a right weighs: a new one is a danger the day the console says so.
  server.state = Object.assign({}, server.state, {capabilities:[{name:"status", level:"see"},
    {name:"govern", level:"full"}, {name:"telepathy", level:"full", description:"reads minds"}]});
  await page.click("#rt-no"); await poll(page);
  await page.click('[data-rights="' + A + '"]');
  await customise(page, "#rt-caps");
  await page.locator('#rt-caps input[value="telepathy"]').check();
  check((await text(page, "#rt-caps .notice")).includes("telepathy"), "its weight is the console's to say");
};
scenarios.both_directions_are_said_apart = async (browser, server) => {
  server.state.managed[0].caps = ["status", "logs", "links"];
  server.state.operators = [{id:A, label:"alpha", caps:["full"]}];
  const page = await open(browser, server, "/fleet");
  const card = page.locator("#nodes article").first();
  const [there, here] = await card.locator(".who-can > div").allInnerTexts();
  check(there.includes("What you can do there") && there.includes("See"), "what I hold there", there);
  check(here.includes("What it can do here") && here.includes("Full control"), "what it holds here", here);
  await card.locator('[data-operator]').click();
  check((await text(page, "#modal-title")).includes("What alpha can do on this machine"), "the right sheet");
};
// ---- an answer that never came -----------------------------------------------------
scenarios.an_unanswered_question_can_be_asked_again = async (browser, server) => {
  server.state.jobs = [{rid:"r1", kind:"status", node:A, state:"failed", why:"no_answer",
    detail:"that machine did not answer", at:2}, {rid:"r0", kind:"update", node:A, state:"failed", why:"auth_failed",
    detail:"no", at:2}];
  const page = await open(browser, server, "/fleet");
  const card = page.locator("#nodes article").first();
  check((await card.innerText()).includes("no answer"), "the card says so", await card.innerText());
  check(!(await page.locator('[data-retry="r0"]').count()), "a refusal is no silence");
  await card.locator('[data-retry="r1"]').click();
  await until("it is asked again", async () => server.sent("/api/fleet/status", A).length === 1);
  server.state = Object.assign({}, server.state, {jobs:server.state.jobs.concat(
    [{rid:"r2", kind:"status", node:A, state:"ok", detail:"", at:3}])});
  await poll(page);
  check(!(await card.innerText()).includes("no answer"), "an answer since then settles it");
};
// ---- a password goes to a machine somebody recognised --------------------------------
async function readyToInstall(browser, server, host){
  server.on["/api/fleet/scan"] = () => ({hosts:[Object.assign({}, HOSTS.hosts[0], host)], networks:[], keys:[]});
  const page = await open(browser, server, "/fleet#deploy");
  await page.click("#scan-btn");
  await page.locator("[data-host]").check();
  await page.fill("#ssh-user", "root"); await page.fill("#ssh-pass", "x");
  await page.click("#deploy-btn");
  return page;
}
const provisions = (server) => server.sent("/api/fleet/provision");
scenarios.an_unknown_key_is_shown_before_the_password_goes = async (browser, server) => {
  const page = await readyToInstall(browser, server, {});
  await until("a question", () => asking(page));
  const said = await text(page, "#confirm-dialog");
  check(said.includes("SHA256:one") && said.includes("192.0.2.7"), "the machine and its key", said);
  await page.click("#confirm-cancel");
  await pause(150);
  check(!provisions(server).length, "the password left before anybody agreed");
  check(await page.locator("#ssh-pass").inputValue() === "x", "and it is still there to send");
  await page.click("#deploy-btn");
  await until("a question", () => asking(page));
  await page.click("#confirm-ok");
  await until("the installation", async () => provisions(server).length === 1);
  check(provisions(server)[0].body.targets[0].known_hosts[0] === "ssh-ed25519 AAAA", "the key agreed to is pinned");
};
scenarios.a_machine_that_shows_no_key_gets_no_password = async (browser, server) => {
  const page = await readyToInstall(browser, server, {keys:[]});
  await until("it is said", () => text(page, "#deploy-state"), (seen) => seen.includes("192.0.2.7"));
  check(!provisions(server).length && !(await asking(page)), "nothing was sent");
};
// ---- docker: what is typed is what is run ---------------------------------------------
const acts = (server, op) => server.sent("/api/fleet/docker").filter((call) => call.body.op === op);
scenarios.a_port_kept_on_the_machine_stays_there = async (browser, server) => {
  const page = await openDocker(browser, server, "containers");
  await page.click("#dk-container-new");
  await page.fill("#rn-image", "img");
  await page.fill("#rn-ports", "127.0.0.1:8080:80\n[::1]:53:53/udp\nlocalhost:9000:9000\n9443:443");
  const seen = await text(page, "#rn-exposed");
  check(seen.split("\n").filter((line) => line.includes("only alpha")).length === 3 &&
        seen.includes("9443/tcp: open to everyone"), "what will be exposed is said", seen);
  await page.click("#rn-go");
  await until("the run", async () => acts(server, "deploy").length);
  check(JSON.stringify(acts(server, "deploy")[0].body.spec.ports) === JSON.stringify([
    {host:8080, container:80, proto:"tcp", address:"127.0.0.1"}, {host:53, container:53, proto:"udp", address:"::1"},
    {host:9000, container:9000, proto:"tcp", address:"127.0.0.1"}, {host:9443, container:443, proto:"tcp"}]),
    "the address travels", acts(server, "deploy")[0].body.spec.ports);
};
scenarios.a_port_not_understood_sends_nothing = async (browser, server) => {
  const page = await openDocker(browser, server, "containers");
  await page.click("#dk-container-new");
  await page.fill("#rn-image", "img");
  for(const bad of ["127.0.0.300:8080:80", "some.host:8080:80", "0:80", "70000:80", "8080", "80:80 90:90",
                    "8080:80\n127.0.0.1:8081:80", "[::1:80:80", "8080:80/sctp"]){
    await page.fill("#rn-ports", bad);
    await page.click("#rn-go");
    await until("the refusal", () => text(page, "#rn-msg"), (seen) => seen.includes("Nothing was sent"));
  }
  check(!acts(server, "deploy").length, "a port that was guessed at", acts(server, "deploy"));
};
scenarios.a_container_window_waits_for_its_answer = async (browser, server) => {
  const held = gate();
  server.on["/api/fleet/docker"] = async ({body}) => {
    if(body.op === "deploy"){ await held.wait; return refuse("no space left"); }
  };
  const page = await openDocker(browser, server, "containers");
  await page.click("#dk-container-new");
  await page.fill("#rn-image", "img:9"); await page.fill("#rn-ports", "127.0.0.1:81:80");
  await page.click("#rn-go");
  await pause(150);
  check(await page.locator("#modal").isVisible(), "it closed before the answer");
  held.open();
  await until("the reason", () => text(page, "#rn-msg"), (seen) => seen.includes("no space left"));
  check(await page.locator("#rn-ports").inputValue() === "127.0.0.1:81:80", "what was typed is lost");
  await page.click("#modal-close");
  await page.click("#dk-container-new");
  check(await page.locator("#rn-image").inputValue() === "img:9", "and is there when it is opened again");
};
scenarios.a_stack_window_closed_by_hand_still_says_how_it_ended = async (browser, server) => {
  const held = gate();
  server.on["/api/fleet/docker"] = async ({body}) => {
    if(body.op === "deploy_stack"){ await held.wait; return refuse("bad yaml"); }
  };
  const page = await openDocker(browser, server);
  await page.click("#dk-stack-new");
  await page.fill("#sk-name", "web2"); await page.fill("#sk-body", "services: {}");
  await page.click("#sk-go");
  await page.click("#modal-close");
  held.open();
  await until("the reason", () => toasts(page), (seen) => seen.includes("bad yaml"));
  await page.click("#dk-stack-new");
  check(await page.locator("#sk-body").inputValue() === "services: {}", "the file typed is lost");
};
scenarios.stopping_a_container_asks_with_both_names = async (browser, server) => {
  const page = await openDocker(browser, server, "containers");
  await until("the container", () => text(page, "#dk-containers"), (seen) => seen.includes("ct-a"));
  for(const press of ['[data-dk="act"][data-action="stop"]', '[data-dk="act"][data-action="restart"]',
                      '[data-dk="remove"]']){
    await unfold(page, "container " + A + " c-a-web");
    await page.click(press);
    await until("a question", () => asking(page));
    const said = await text(page, "#confirm-dialog");
    check(said.includes("alpha") && said.includes("ct-a"), "it names both", said);
    await page.click("#confirm-cancel");
  }
  await pause(100);
  check(!acts(server, "act").length && !acts(server, "remove").length, "cancelled, and sent all the same");
};
scenarios.two_quick_ticks_both_hold = async (browser, server) => {
  const held = gate();
  let first = true;
  server.on["/api/fleet/stacks"] = async ({body}) => {
    if(first){ first = false; await held.wait; }
    server.state = Object.assign({}, server.state, {managed:server.state.managed.map((node) =>
      node.id === body.node ? Object.assign({}, node, {update_stacks:body.stacks}) : node)});
  };
  const page = await openDocker(browser, server);
  await until("the stacks", () => stacks(page), (seen) => seen.length === 2);
  for(const name of ["web", "only-a"]){
    await unfold(page, "stack " + A + " " + name);
    await page.locator('[data-dk-pick="' + name + '"]').check();
  }
  held.open();
  await until("both", async () => server.state.managed[0].update_stacks.length === 2);
  await poll(page);
  check(await page.isChecked('[data-dk-pick="web"]') && await page.isChecked('[data-dk-pick="only-a"]'),
        "one tick undid the other");
};
scenarios.a_tick_that_was_refused_says_so_and_goes_back = async (browser, server) => {
  server.on["/api/fleet/stacks"] = () => refuse("not a stack here");
  const page = await openDocker(browser, server);
  await until("the stacks", () => stacks(page), (seen) => seen.length === 2);
  await unfold(page, "stack " + A + " web");
  await page.locator('[data-dk-pick="web"]').click();
  await until("the reason", () => toasts(page), (seen) => seen.includes("not a stack here"));
  await until("the box", async () => !(await page.isChecked('[data-dk-pick="web"]')));
};
// ---- a list that is being read is left alone --------------------------------------------
scenarios.a_list_that_did_not_change_is_not_rebuilt = async (browser, server) => {
  server.state.managed[0].label = "o'brien & \"co\"";
  const page = await open(browser, server, "/fleet");
  const lists = ["#shell-node", "#dk-node", "#scan-from", "#logs-node"];
  await page.evaluate((ids) => { window.KEPT = ids.map((id) => document.querySelector(id).lastElementChild); }, lists);
  await poll(page); await poll(page);
  const same = await page.evaluate((ids) =>
    ids.map((id, at) => document.querySelector(id).lastElementChild === window.KEPT[at]), lists);
  check(same.every(Boolean), "an open list closes at every poll", same);
};
// ---- logs: the cards know the rule before the log is opened --------------------------------
scenarios.a_card_says_what_is_done_about_its_log = async (browser, server) => {
  server.state.managed[0].allows = CAPS.concat(["logs"]);
  server.state.managed[0].log_policy = {policy:"never", megabytes:4, own:["policy"]};
  server.state.log_defaults = {policy:"active", megabytes:4};
  server.on["/api/fleet/logs-policy"] = () => refuse("no such machine");
  const page = await open(browser, server, "/fleet");
  const picker = '[data-log-policy="' + A + '"]';
  await until("the rule", () => page.locator(picker).count());
  check(await page.locator(picker).inputValue() === "never", "its own rule, before the log was opened");
  await unfold(page, "machine " + A);
  await pick(page, picker, "always");
  await until("the reason", () => toasts(page), (seen) => seen.includes("no such machine"));
  await until("it goes back", () => page.locator(picker).inputValue(), (seen) => seen === "never");
  await pick(page, picker, "");
  await until("the request", async () => server.sent("/api/fleet/logs-policy", A).length === 2);
  check(server.sent("/api/fleet/logs-policy", A)[1].body.inherit === true, "back to the default");
};
// ---- groups read their answer ---------------------------------------------------------------
scenarios.a_refused_group_stays_on_screen = async (browser, server) => {
  server.state.groups = [{name:"web", nodes:[A]}, {name:"db", nodes:[B]}];
  server.on["/api/fleet/groups"] = ({body}) => refuse(body.to === "db" || body.group === "db"
    ? "there is already a group with that name" : "too many groups");
  const page = await open(browser, server, "/fleet");
  const ops = () => server.sent("/api/fleet/groups").map((call) => call.body.op).join();
  await page.evaluate(() => groupDialog("web"));
  await page.fill("#gp-name", "db");
  await page.click("#gp-ok");
  await until("the name is taken", () => text(page, "#gp-msg"), (seen) => seen.includes("Another group"));
  await page.fill("#gp-name", "web2");
  await page.click("#gp-ok");
  await until("the reason", () => text(page, "#gp-msg"), (seen) => seen.includes("too many groups"));
  check(ops() === "rename,rename", "a refused name went further", ops());
  server.on["/api/fleet/groups"] = undefined;
  await page.click("#gp-ok");
  await until("both steps", async () => ops(), (seen) => seen === "rename,rename,rename,set");
  const [renamed, set] = server.sent("/api/fleet/groups").slice(-2).map((call) => call.body);
  check(renamed.group === "web" && renamed.to === "web2" && set.group === "web2" && set.create === false,
        "renamed, then what is in it", [renamed, set]);
  await until("it closes", async () => !(await page.locator("#modal").isVisible()));
  await page.evaluate(() => groupDialog(""));
  await page.fill("#gp-name", "db");
  await page.click("#gp-ok");
  await until("a new one", async () => server.sent("/api/fleet/groups").pop().body.create === true);
  await until("it closes", async () => !(await page.locator("#modal").isVisible()));
  server.on["/api/fleet/groups"] = () => ({ok:true, groups:["web"]});
  await page.evaluate((id) => nodeGroupsDialog(id), A);
  await page.fill("#ng-new", "bad/name");
  await page.click("#ng-ok");
  await until("what was not kept", () => text(page, "#ng-msg"), (seen) => seen.includes("bad/name"));
};
// ---- S68: what is pasted is text, whatever it is made of --------------------------------------
async function shell(browser, server){
  const page = await open(browser, server, "/term");
  await pick(page, "#node", A);
  await page.click("#open");
  await live(server, A, page);
  return page;
}
scenarios.a_paste_is_text_and_never_a_key = async (browser, server) => {
  const page = await shell(browser, server);
  await page.evaluate(() => { TERM_SESSION.term.bracketed = true; });
  await page.evaluate(() => { TERM_SESSION.paste("one\x1b[20\x1b[201~1~\rtwo\x03\x9b201~\x00three\ttab"); });
  await until("the paste", async () => server.typed(A), (seen) => seen.endsWith("\x1b[201~"));
  const seen = server.typed(A);
  check(seen.startsWith("\x1b[200~") && seen.split("\x1b").length === 3, "the paste closed its own bracket", seen);
  check(!/[\x00-\x08\x0b\x0c\x0e-\x1a\x1c-\x1f\x7f-\x9f]/.test(seen), "a control character went through", seen);
  check(seen.includes("three\ttab"), "what is text stays", seen);
};
scenarios.several_lines_are_not_run_unasked = async (browser, server) => {
  const page = await shell(browser, server);
  await page.evaluate(() => { TERM_SESSION.paste("ls\nreboot\n"); });
  await until("a question", () => asking(page));
  check((await text(page, "#confirm-dialog")).includes("reboot"), "what would run is shown");
  await page.click("#confirm-cancel");
  await pause(100);
  check(server.typed(A) === "", "it ran", server.typed(A));
  await page.evaluate(() => { TERM_SESSION.paste("plain"); });
  await until("one line does not ask", async () => server.typed(A) === "plain");
};
scenarios.a_long_paste_arrives_whole_and_in_order = async (browser, server) => {
  const page = await shell(browser, server);
  const long = Array.from({length:6000}, (_, at) => "é" + at).join(" ");
  let late = 60;
  server.on["/api/fleet/input"] = async () => { await pause(late); late = 0; };
  await page.evaluate((said) => { TERM_SESSION.term.bracketed = true; TERM_SESSION.paste(said); }, long);
  const whole = () => Buffer.concat(server.sent("/api/fleet/input", A)
    .map((call) => Buffer.from(call.body.data, "base64"))).toString();
  await until("all of it", async () => whole().length, (seen) => seen >= long.length + 12);
  check(whole() === "\x1b[200~" + long + "\x1b[201~", "it arrived cut, twice or out of order");
  check(server.sent("/api/fleet/input", A).every((call) => Buffer.from(call.body.data, "base64").length <= 8192),
        "a piece the machine drops for its size");
};
scenarios.keys_that_did_not_arrive_are_said = async (browser, server) => {
  const page = await shell(browser, server);
  server.on["/api/fleet/input"] = () => refuse("no such session");
  await page.click("#term"); await page.keyboard.type("x");
  await until("the reason", () => toasts(page), (seen) => seen.includes("did not arrive") && seen.includes("no such session"));
};
scenarios.a_flood_of_output_leaves_the_page_alive = async (browser, server) => {
  const page = await shell(browser, server);
  const worst = await page.evaluate(async () => {
    let last = performance.now(), worst = 0, on = true;
    (function beat(){ const now = performance.now(); worst = Math.max(worst, now - last); last = now;
                      if(on) setTimeout(beat, 0); })();
    await TERM_SESSION.feed(TERM_SESSION.turn,
      "a\x1b[999999999b\x1b[999999999S\x1b[999999999L\x1b[999999999I".repeat(1500));
    on = false;
    return worst;
  });
  check(worst < 1000, "the page was held", worst);
};
scenarios.signing_in_again_keeps_the_one_session = async (browser, server) => {
  const page = await shell(browser, server);
  await page.evaluate(() => { window.FIRST = TERM_SESSION; SESSION.onLost(); });
  await page.evaluate(() => enter());
  await pause(200);
  check(await page.evaluate(() => TERM_SESSION === window.FIRST), "a second session over the first");
  check(await page.locator("#term textarea, #term [contenteditable]").count() <= 1, "two inputs");
  await until("it is alive again", () => page.evaluate(() => TERM_SESSION.live()));
  await page.click("#term"); await page.keyboard.type("z");
  await until("one key", async () => server.typed(A), (seen) => seen === "z");
  check(server.sent("/api/fleet/shell", A).length === 1, "and no second shell on the machine");
};
scenarios.the_rail_shows_where_the_page_is = async (browser, server) => {
  const page = await open(browser, server, "/fleet#logs");
  check(await page.locator('#nav-tools [data-tab="logs"]').isVisible(), "the section is behind a fold");
  await page.setViewportSize({width:390, height:844});
  await page.evaluate(() => ROUTER.go("nodes"));
  await page.locator("#nav-tools > summary").click();
  await page.locator('#nav-tools [data-tab="docker"]').click();
  check(!(await page.locator('#nav-tools [data-tab="docker"]').isVisible()), "the menu stays over the page");
};

// `toggle` is told a moment after the click; a card drawn again in between must
// still know what was opened.
scenarios.what_was_unfolded_stays_open_when_the_card_is_drawn_again = async (browser, server) => {
  const page = await open(browser, server, "/fleet");
  const kept = await page.evaluate((id) => {
    const at = '[data-fold="machine ' + id + '"]';
    document.querySelector(at + " > summary").click();
    ST.managed[0].label = "renamed"; paintNodes();
    return document.querySelector(at).open;
  }, A);
  check(kept, "it folded under the reader");
};

// ---- a refusal with a word ----------------------------------------------------------
scenarios.a_stack_of_that_name_is_replaced_only_when_asked = async (browser, server) => {
  server.on["/api/fleet/docker"] = ({body}) => body.op !== "deploy_stack" || body.replace ? undefined
    : {status:502, body:{ok:false, error:"there is already one", code:"stack_exists"}};
  const page = await openDocker(browser, server);
  await page.click("#dk-stack-new");
  await page.fill("#sk-name", "web"); await page.fill("#sk-body", "services: {}");
  await page.click("#sk-go");
  await until("a question", () => asking(page));
  const said = await text(page, "#confirm-dialog");
  check(said.includes("web") && said.includes("alpha") && said.includes("Replace the existing stack"), "what, and where", said);
  await page.click("#confirm-cancel");
  await pause(100);
  check(acts(server, "deploy_stack").length === 1, "replaced without a yes");
  await page.click("#sk-go");
  await until("a question", () => asking(page));
  await page.click("#confirm-ok");
  await until("the replacement", async () => acts(server, "deploy_stack").map((call) => call.body.replace).join(),
              (seen) => seen === "false,false,true");
};
const OTHER_KEY = [{type:"ed25519", line:"ssh-ed25519 BBBB", fingerprint:"SHA256:two"}];
for(const far of [false, true])
  scenarios["a_key_that_changed_is_compared_again" + (far ? "_remotely" : "")] = async (browser, server) => {
    const row = {host:"192.0.2.7", ok:false, code:"host_key_changed", error:"raw words", keys:OTHER_KEY};
    server.on["/api/fleet/provision"] = () => far ? {rid:"p1"} : {results:[row]};
    if(far) server.state.jobs = [{rid:"p1", kind:"provision", node:A, state:"failed", why:"", detail:"0/1", results:[row], at:2}];
    const page = await readyToInstall(browser, server, {});
    await until("a question", () => asking(page));
    await page.click("#confirm-ok");
    await until("what failed", () => text(page, "#deploy-failed"),
                (seen) => seen.includes("another key") && seen.includes("192.0.2.7"));
    await page.click("[data-compare]");
    await until("the new key", () => text(page, "#confirm-dialog"),
                (seen) => seen.includes("SHA256:two") && seen.includes("another machine answers"));
    await page.click("#confirm-cancel");
    check(provisions(server).length === 1 && await page.locator("[data-compare]").count() === 1, "a no changes nothing");
    await page.click("[data-compare]");
    await page.click("#confirm-ok");
    await until("it says what is next", () => text(page, "#deploy-state"), (seen) => seen.includes("password again"));
    check(provisions(server).length === 1, "it was sent again unasked");
    await page.fill("#ssh-pass", "x");
    await page.click("#deploy-btn");
    await until("the second try", async () => provisions(server).length === 2);
    check(JSON.stringify(provisions(server)[1].body.targets[0].known_hosts) === '["ssh-ed25519 BBBB"]',
          "the key agreed to is the one pinned", provisions(server)[1].body.targets);
  };
scenarios.a_failed_installation_says_what_to_do = async (browser, server) => {
  server.on["/api/fleet/provision"] = () => ({results:[
    {host:"192.0.2.7", ok:false, code:"auth_failed", error:"Permission denied", keys:[]},
    {host:"192.0.2.8", ok:false, code:"constructor", error:"<b>odd</b>", keys:7}, {host:"192.0.2.9", ok:true}]});
  const page = await readyToInstall(browser, server, {});
  await until("a question", () => asking(page));
  await page.click("#confirm-ok");
  const seen = await until("what failed", () => text(page, "#deploy-failed"), (said) => said.includes("192.0.2.8"));
  check(seen.includes("Check the user name") && seen.includes("Permission denied") && seen.includes("<b>odd</b>") &&
        !seen.includes("192.0.2.9"), "each in words", seen);
  check((await text(page, "#deploy-state")).includes("1"), "and how many went well");
  check(!(await page.locator("[data-compare]").count()), "no key to compare there");
};
// ---- what this node runs in is not stopped from here ------------------------------------
scenarios.the_nodes_own_container_and_stack_are_left_alone = async (browser, server) => {
  const own = (extra) => ({body}) => {
    const said = docker(body);
    if(body.op === "containers") said.items[0].own = true;
    if(body.op === "stacks") Object.assign(said.items[0], {own:true}, extra);
    return said;
  };
  for(const method of ["compose", "portainer"]){
    server.on["/api/fleet/docker"] = own({method});
    const page = await openDocker(browser, server);
    await until("the stacks", () => stacks(page), (seen) => seen.length === 2);
    const card = page.locator("#dk-stacks article").first();
    await unfold(page, "stack " + A + " web");
    check((await card.innerText()).includes("NMesh runs in this stack"), "why, in a line", await card.innerText());
    check(!(await card.locator('[data-dk="stack"]').count()), "it could be stopped");
    check(await card.locator('[data-dk="update"]').count() === (method === "portainer" ? 1 : 0), "updated by " + method);
    await page.evaluate(() => ROUTER.go("docker", "containers"));
    await until("the container", () => text(page, "#dk-containers"), (seen) => seen.includes("NMesh runs in this container"));
    check(!(await page.locator('#dk-containers [data-dk="act"], #dk-containers [data-dk="recreate"], ' +
      '#dk-containers [data-dk="remove"]').count()), "it could be stopped");
    check(await page.locator('#dk-containers [data-dk="logs"]').count() === 1, "its log is still there");
    await page.close();
  }
};
// ---- what the snapshot says and nobody asked ---------------------------------------------
scenarios.what_nobody_would_have_known_is_said = async (browser, server) => {
  server.state.turned_away = 3;
  server.state.to_tell = {[C]:"cut-off"};
  server.state.passwords = [{node:A, label:"alpha", host:"", at:1, read_at:100, forget_at:700},
                            {node:B, label:"beta", host:"", at:1, read_at:0, forget_at:0}];
  server.on["/api/fleet/password"] = () => ({password:"s3cret", label:"beta", forget_at:700});
  server.state.groups = [{name:"web", nodes:[A, B]}];
  server.state.managed[1].allows = ["status"];
  server.on["/api/fleet/update-group"] = () => ({ok:true, started:[A], refused:[B, C],
    why:{[B]:"that node has not granted updates", [C]:"it could not be asked"}});
  const page = await open(browser, server, "/fleet");
  check((await text(page, "#to-tell")).includes("cccc"), "who has not heard", await text(page, "#to-tell"));
  const waiting = await text(page, "#passwords");
  check(waiting.includes("Already shown") && waiting.includes("ten minutes"), "how long is left", waiting);
  await page.locator("[data-reveal-password]").nth(1).click();
  await until("the password", () => text(page, "#modal"), (seen) => seen.includes("s3cret") && seen.includes("forgotten here at"));
  await page.click("#modal-close");
  await page.evaluate(() => { document.querySelector("#groups").closest("details").open = true; });
  await page.click('[data-group-update="web"]');
  await pause(100);
  if(await asking(page)) await page.click("#confirm-ok");
  await until("who was left out", () => toasts(page),
              (seen) => seen.includes("beta: it does not allow") && seen.includes("could not be asked"));
  await page.evaluate(() => ROUTER.go("access"));
  check((await text(page, "#turned-away")).includes("3 requests"), "requests nobody saw");
};

(async () => {
  const browser = await chromium.launch(
    {executablePath: process.env.NMESH_CHROMIUM || undefined});
  let failed = 0;
  for(const [name, run] of Object.entries(scenarios)){
    if(ONLY.length && !ONLY.includes(name)) continue;
    const server = new Console();
    const context = await browser.newContext({viewport:{width:1300, height:900}});
    let error = "";
    try{
      await Promise.race([run(context, server), pause(30000).then(() => {
        throw new Error("the scenario hung");
      })]);
    }
    catch(problem){ error = String(problem.message || problem).split("\n").slice(0, 4).join(" | "); }
    server.parked.open();
    await context.close().catch(() => {});
    if(error) failed++;
    console.log(JSON.stringify({name, ok:!error, error}));
  }
  await browser.close();
  process.exit(failed ? 1 : 0);
})();

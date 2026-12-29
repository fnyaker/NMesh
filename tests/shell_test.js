// The runtime every page shares (`src/webassets/ui.py`), run whole in a page
// that is only as real as these checks need.
//
// Held here: a repaint that changes nothing writes nothing, and keeps a table a
// table; signing in twice wires nothing twice; the refresh interval stays
// inside its bounds.
const src = require('fs').readFileSync(process.argv[2], 'utf8');

let fails = 0;
function check(name, ok, detail){
  if(!ok){ fails++; console.log("FAIL", name, detail === undefined ? "" : JSON.stringify(detail)); }
  else console.log("ok  ", name);
}

// ---- just enough of a document --------------------------------------------
// What an element hands back is what the browser serialised, not what was
// assigned: an apostrophe comes back bare, and only a table's own elements and
// a `<template>` keep a row.
const KEEPS_ROWS = ["template", "tbody"];
let listeners = 0;
class Node {
  constructor(tag){ this.tag = tag; this.html = ""; this.writes = 0; this.heard = {};
    this.dataset = {}; this.hidden = false; this.value = ""; this.options = [];
    this.classList = {toggle(){}, add(){}, remove(){}}; this.style = {}; this.attributes = {}; }
  get innerHTML(){ return this.html; }
  set innerHTML(value){
    this.writes++;
    let held = String(value).replace(/&#39;/g, "'");
    if(!KEEPS_ROWS.includes(this.tag)) held = held.replace(/<\/?t[rd]>/g, "");
    this.html = held;
  }
  // A template's children are in `.content`, out of reach of `textContent`.
  set textContent(value){ if(this.tag !== "template") this.html = String(value); }
  get textContent(){ return this.tag === "template" ? "" : this.html; }
  addEventListener(name, fn){ listeners++; (this.heard[name] = this.heard[name] || []).push(fn); }
  fire(name, event){ (this.heard[name] || []).forEach((fn) => fn(Object.assign(
    {target:this, preventDefault(){}, stopPropagation(){}}, event))); }
  setAttribute(name, value){ this.attributes[name] = value; }
  getAttribute(name){ return this.attributes[name]; }
  appendChild(child){ this.options.push(child); }
  querySelector(){ return null; }
  querySelectorAll(){ return []; }
  closest(){ return null; }
  contains(){ return false; }
}
const byId = {};
const page = new Node("document");
page.documentElement = new Node("html");
page.body = new Node("body");
page.getElementById = (id) => byId[id] = byId[id] || new Node("div");
page.createElement = (tag) => new Node(tag);
global.document = page;
global.window = new Node("window");
global.location = {hash:"", search:""};
global.MutationObserver = class { observe(){} };
global.matchMedia = () => ({matches:false});
const kept = {};
global.localStorage = {getItem:(k) => k in kept ? kept[k] : null,
  setItem(k, v){ kept[k] = String(v); }, removeItem(k){ delete kept[k]; }};
global.sessionStorage = {getItem:() => null, setItem(){}, removeItem(){}};
const intervals = [];
global.setInterval = (fn, ms) => { intervals.push(ms); return intervals.length; };
global.clearInterval = () => {};
global.CHANGES = {start(){}, stop(){}};

eval(src + "\n;Object.assign(globalThis, {setHTML, mountShell, HTML_PROBE, THEME, ROUTER, REFRESH});");

// ---- a repaint ------------------------------------------------------------
const list = new Node("div");
setHTML(list, "<p>It&#39;s quiet</p>");
check("the first paint is written", list.innerHTML === "<p>It's quiet</p>", list.innerHTML);
const painted = list.writes;
setHTML(list, "<p>It&#39;s quiet</p>");
check("the same markup is not written again", list.writes === painted, list.writes);
setHTML(list, "<p>It&#39;s busy</p>");
check("changed markup is", list.innerHTML === "<p>It's busy</p>", list.innerHTML);
const body = new Node("tbody");
setHTML(body, "<tr><td>a</td></tr>");
check("a table row is painted as a row", body.innerHTML === "<tr><td>a</td></tr>", body.innerHTML);
check("nothing is left in the probe", HTML_PROBE.innerHTML === "", HTML_PROBE.innerHTML);

// ---- signing in twice -----------------------------------------------------
let routed = 0, ran = 0;
const job = () => { ran++; };
function signIn(){ mountShell(); ROUTER.start(() => { routed++; }); REFRESH.mount(job); }
signIn();
const wired = listeners;
check("the first sign-in wires the page", wired > 10, wired);
signIn();
check("the second wires nothing more", listeners === wired, {wired, listeners});
const before = THEME.current();
byId["theme-toggle"].fire("click");
check("one press changes the theme", THEME.current() !== before, before);
ran = 0;
byId["refresh-now"].fire("click");
check("one press reads once", ran === 1, ran);
check("a job registered twice is one job", REFRESH.jobs.length === 1, REFRESH.jobs.length);

// ---- the interval ---------------------------------------------------------
for(const [asked, held] of [["7", 7], ["0", 0], ["-4", 0], ["31", 30], ["999999", 30]]){
  check("an interval of " + asked + " is " + held, REFRESH.set(asked) === held, REFRESH.read());
  check("…and is remembered so", kept.nmesh_refresh === String(held), kept.nmesh_refresh);
}
kept.nmesh_refresh = "100000";
check("a stored interval is held to the same bound", REFRESH.read() === 30, REFRESH.read());
check("what is not a number changes nothing", REFRESH.set("soon") === 30);
kept.nmesh_refresh = "soon";
check("a stored value that is not a number is the default",
      REFRESH.read() === REFRESH.DEFAULT, REFRESH.read());
intervals.length = 0;
REFRESH.set("0");
check("zero arms no timer", intervals.length === 0, intervals);
REFRESH.set("5");
check("five seconds arms one, of five seconds", intervals.join() === "5000", intervals);

process.exit(fails ? 1 : 0);

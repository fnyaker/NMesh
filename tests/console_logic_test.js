// The rules under the console's buttons, run on the code the pages ship but
// without a browser: node console_logic_test.js <ui.js> <console.js>
const fs = require('fs');
const [uiSource, consoleSource] = process.argv.slice(2)
  .map((path) => fs.readFileSync(path, 'utf8'));

let fails = 0;
function same(name, got, wanted){
  const a = JSON.stringify(got), b = JSON.stringify(wanted);
  if(a !== b) fails++;
  console.log(a === b ? 'ok  ' : 'FAIL', name, a === b ? '' : a + ' not ' + b);
}
// One top-level declaration, from its first line to the brace that closes it at
// the margin.
function piece(source, head){
  const at = source.indexOf('\n' + head);
  if(at < 0) throw new Error('not in the page: ' + head);
  const end = source.slice(at + 1).search(/\n\}[;]?\n/);
  return source.slice(at + 1, at + 1 + end + 3);
}

// ---- the router, over just enough of a document ---------------------------
class El {
  constructor(tag, cls, data, children){
    Object.assign(this, {tag, cls, dataset: data || {}, children: children || [],
                         hidden: false, attributes: {}, textContent: ''});
  }
  setAttribute(name, value){ this.attributes[name] = value; }
  matches(selector){
    const m = /^([a-z]*)((?:\.[a-z-]+)*)\[data-([a-z-]+)\]$/.exec(selector);
    if(!m) throw new Error('this document does not know ' + selector);
    const name = m[3].replace(/-(.)/g, (_, c) => c.toUpperCase());
    return (!m[1] || m[1] === this.tag) && name in this.dataset &&
      m[2].split('.').filter(Boolean).every((c) => this.cls.split(' ').includes(c));
  }
  all(selector){
    return this.children.flatMap((child) =>
      [...(child.matches(selector) ? [child] : []), ...child.all(selector)]);
  }
}
const div = (data, children) => new El('div', '', data, children);
const screen = (name, subs) => new El('section', 'content panel', {panel: name}, subs);
const SETTINGS = ['identity', 'updates', 'security', 'config', 'logs'];
// A widget wearing the router's own attribute, whatever the pages do today:
// the router must not take it for a screen.
const widget = div({}, [div({panel: 'status'}), div({panel: 'settings'})]);
const body = div({}, [
  screen('network', [div({sub: 'peers'}), div({sub: 'reach'}, [widget])]),
  screen('settings', SETTINGS.map((sub) => div({sub}))),
]);
global.$$ = (selector, root) => (root || body).all(selector);
global.document = {body, title: ''};
global.location = {hash: ''};
global.history = {pushState: (_a, _b, hash) => { location.hash = hash; }};
global.window = {addEventListener(){}};
eval(piece(uiSource, 'const ROUTER = {') + ';globalThis.ROUTER = ROUTER;');

const visible = () => body.children.filter((panel) => !panel.hidden)
  .flatMap((panel) => panel.children.filter((sub) => !sub.hidden)
    .map((sub) => panel.dataset.panel + '/' + sub.dataset.sub));
for(const order of [SETTINGS, [...SETTINGS].reverse()]){
  ROUTER.go('network', 'reach');
  same('reachability', visible(), ['network/reach']);
  for(const sub of order){
    ROUTER.go('settings', sub);
    same('settings/' + sub, visible(), ['settings/' + sub]);
  }
}
same('the widget was left alone', widget.children.map((el) => el.hidden), [false, false]);

// ---- listeners -------------------------------------------------------------
eval(piece(consoleSource, 'function punchPort(') +
     piece(consoleSource, 'function listenerRemoval(') +
     ';globalThis.punchPort = punchPort; globalThis.listenerRemoval = listenerRemoval;');
const node = (listening, port) => ({listening, transport_details: [
  {scheme: 'tcp'},
  {scheme: 'udp', hole_punch: port === undefined ? {} : {udp_port: port}}]});
same('up', punchPort(node([], 47201), 'udp'), 47201);
same('down', punchPort(node([], null), 'udp'), null);
same('not said', punchPort(node([]), 'udp'), null);
same('a medium that cannot punch', punchPort(node([], 47201), 'tcp'), null);
same('nothing known yet', punchPort(null, 'udp'), null);
const A = 'tcp://0.0.0.0:9000', B = 'tcp://0.0.0.0:9002', U = 'udp://0.0.0.0:9001';
same('one of two', listenerRemoval(node([A, B, U], 9001), A),
     {scheme: 'tcp', last: false, op: 'network.unlisten', params: {uri: A}});
same('the last of its medium', listenerRemoval(node([A, U], 9001), A),
     {scheme: 'tcp', last: true, op: 'network.unlisten', params: {uri: A}});
same('the punching one is stopped by name', listenerRemoval(node([A, U], 9001), U),
     {scheme: 'udp', last: true, op: 'network.udp', params: {action: 'stop'}});
same('another one of that medium is not',
     listenerRemoval(node([U, 'udp://0.0.0.0:7000'], 9001), 'udp://0.0.0.0:7000'),
     {scheme: 'udp', last: false, op: 'network.unlisten',
      params: {uri: 'udp://0.0.0.0:7000'}});

// ---- the configuration form ------------------------------------------------
eval(piece(consoleSource, 'function changedSettings(') +
     ';globalThis.changedSettings = changedSettings;');
const FORM = [
  {name: 'veil', editable: true, shown: ''}, {name: 'pseudo', editable: true, shown: 'a'},
  {name: 'stun', editable: true, shown: true}, {name: 'launch', editable: false, shown: ''},
];
const typed = (values) => changedSettings(FORM, (setting) =>
  setting.name in values ? values[setting.name] : setting.shown);
same('untouched', typed({}), {});
same('one field', typed({pseudo: 'b'}), {pseudo: 'b'});
same('emptied, and a box', typed({pseudo: '', stun: false}), {pseudo: '', stun: false});
same('not editable', typed({launch: 'x'}), {});
same('a field that is gone', typed({pseudo: undefined}), {});

// ---- a refused sign-in -----------------------------------------------------
global.t = (key, params) => params ? key + ' ' + params.count : key;
eval(piece(uiSource, 'function loginRefusal(') + ';globalThis.loginRefusal = loginRefusal;');
const locked = (retry_after) => loginRefusal(429, {ok: false, error: 'locked', retry_after});
same('seconds', locked(42), 'login.locked_seconds 42');
same('rounded up', locked(0.2), 'login.locked_seconds 1');
same('a minute is sixty seconds', locked(60), 'login.locked_seconds 60');
same('minutes, rounded up', locked(61), 'login.locked_minutes 2');
for(const junk of [undefined, null, 0, -5, 'soon', {}, 'Infinity'])
  same('no wait said: ' + JSON.stringify(junk), locked(junk), 'login.locked');
same('an older console', loginRefusal(429, {error: 'too many attempts, locked out'}),
     'login.locked');
same('no body at all', loginRefusal(429, null), 'login.locked');
same('a wrong password', loginRefusal(401, {error: 'invalid password'}), 'invalid password');
same('nothing said', loginRefusal(500, {}), 'login.failed');
same('no room to check it', loginRefusal(503, {error: 'busy', retry_after: 1}), 'login.busy');
same('another 503', loginRefusal(503, {error: 'stopping'}), 'stopping');

// ---- applied, and written down ---------------------------------------------
const told = [];
global.toast = (...said) => told.push(said);
global.saidIn = (row, field) => (row || {})[field] || '';
eval(piece(consoleSource, 'function warnUnsaved(') + ';globalThis.warnUnsaved = warnUnsaved;');
for(const quiet of [undefined, null, {}, {persisted: true}]) warnUnsaved(quiet);
same('saved, or nothing said about it', told, []);
warnUnsaved({persisted: false, note: 'no file'});
same('not saved', told, [['console.applied_not_saved', 'warn', 'no file']]);

// ---- a drawing handed over by another node ----------------------------------
eval(uiSource.slice(uiSource.indexOf('const QR_SVG'), uiSource.indexOf('function qrHTML(')) +
     piece(uiSource, 'function qrHTML(') + ';globalThis.qrHTML = qrHTML;');
const DRAWN = '<svg xmlns="http://www.w3.org/2000/svg" width="9"><rect x="1" fill="#000"/></svg>';
same('squares', qrHTML(DRAWN), '<div class="qr-holder">' + DRAWN + '</div>');
for(const other of [undefined, 7, '<img src=x>', DRAWN + '<a href="//x">',
                    '<svg onload="x"></svg>', '<svg><a href="//x"></a></svg>'])
  same('not squares: ' + other, qrHTML(other), '');

// ---- alerts: ours in the reader's language, anybody else's as they came ------
{
  const run = new Function('STRINGS', 't', 'plainName',
    piece(consoleSource, 'function alertText(alert){') + ';return alertText;');
  const said = run({'console.alert.listen': 1, 'console.alert.choose': 1},
    (key, params) => key + JSON.stringify(params), (text) => 'plain ' + text);
  same('an alert with an address', said({source: 'network', key: 'listen:tcp://192.0.2.1:9000',
    summary: 'in English'}), 'console.alert.listen{"address":"plain tcp://192.0.2.1:9000"}');
  same('an alert of the network', said({source: 'network', key: 'network:choose',
    summary: 'in English'}).split('{')[0], 'console.alert.choose');
  same('one this page never heard of', said({source: 'network', key: 'network:brand_new',
    summary: 'in English'}), 'plain in English');
  same('an app cannot borrow our words', said({source: 'app', key: 'network:choose',
    summary: 'mine'}), 'plain mine');
}

process.exit(fails ? 1 : 0);

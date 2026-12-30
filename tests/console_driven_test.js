// The console driving another machine, and what it does with that machine's
// answers. Run by test_console_browser.py, on a real console:
//   node console_driven_test.js <scenario> <url> <password>
//
// The machine being driven is this file: its answers are the local node's own,
// changed on the way back. That is exactly what a hostile one may send, and it
// is the only way to have it send it.
const {chromium} = require(process.env.NMESH_PLAYWRIGHT || 'playwright');
const [scenario, url, password] = process.argv.slice(2);

let fails = 0;
function check(name, ok, detail){
  if(!ok) fails++;
  console.log(ok ? 'ok  ' : 'FAIL', name,
              ok || detail === undefined ? '' : JSON.stringify(detail));
}
const FAR = 'ab'.repeat(20), OTHER = 'cd'.repeat(20);
const id = (n) => String(n).padStart(2, '0').repeat(20);

// What the driven machine says. `far.answer[op]` replaces the local answer,
// `far.edit` sees every one of them, `far.refuse[op]` says no.
const far = {answer: {}, refuse: {}, edit: null, asked: [], down: false};
const sent = (op) => far.asked.filter((call) => call.op === op);
// Until the page has asked for `op` `count` times: a busy machine takes longer
// than any fixed pause. Ten seconds without it, and the check that follows fails.
async function arrived(op, count){
  for(let i = 0; i < 200 && sent(op).length < count; i++)
    await new Promise((done) => setTimeout(done, 50));
}
async function drive(page){
  await page.route('**/api/remote/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if(path.endsWith('/targets'))
      return route.fulfill({json: {available: true, targets: [
        {id: FAR, label: 'garage', connected: !far.gone, passwordless: false, caps: ['manage']},
        {id: OTHER, label: 'attic', connected: true, passwordless: false, caps: ['manage']}]}});
    return route.fulfill({json: {ok: true}});
  });
  await page.route('**/api/control', async (route) => {
    const request = route.request(), headers = request.headers();
    const call = request.postDataJSON() || {};
    const remote = !!headers['x-nmesh-node'];
    if(!remote && !far.local) return route.fallback();
    if(call.op) far.asked.push(call);
    if(far.down) return route.abort();
    const say = (body) => route.fulfill({json: {v: 1, id: call.id, ...body}})
      .catch(() => {});
    if(far.refuse[call.op])
      return say({ok: false, code: 'conflict', error: far.refuse[call.op], detail: {},
                  ...(far.refusal || {})});
    let result = far.answer[call.op];
    if(typeof result === 'function') result = result(call.params || {});
    if(result === undefined){
      delete headers['x-nmesh-node'];
      let reply = null;
      try{ reply = await (await route.fetch({headers})).json(); }
      catch(_){ return route.abort().catch(() => {}); }
      if(!reply.ok) return say(reply);
      result = reply.result;
    }
    if(far.edit) result = far.edit(call.op, result, call.params || {}) || result;
    return say({ok: true, result});
  });
}

async function signIn(page, expert = true){
  await page.goto(url);
  await page.fill('#password', password);
  await page.click('#login-form button[type=submit]');
  await page.waitForSelector('#shell:not(.hidden)');
  await page.evaluate((on) => EXPERT.set(on), expert);
  await page.waitForFunction(() => !!STATE);
}
const goFar = async (page, node = FAR) => {
  await page.waitForFunction((wanted) =>
    [...document.getElementById('ctx-node').options].some((o) => o.value === wanted), node);
  await page.selectOption('#ctx-node', node);
  await page.waitForFunction((wanted) => CONTEXT.node === wanted && !!STATE, node);
};
const at = (page, hash) => page.evaluate((wanted) => { location.hash = wanted; }, '#' + hash)
  .then(() => page.waitForTimeout(150));
const text = (page, selector) => page.locator(selector).first().innerText();
const SCREENS = ['home', 'machines', 'machines/network', 'machines/add/invite', 'machines/add/use', 'apps', 'settings',
  'advanced/network', 'advanced/trust', 'advanced/publishing', 'advanced/config',
  'advanced/diagnostics', 'advanced/developer'];

// ---- a machine that says everything there is to say -------------------------
const quality = {rtt_ms: 12, best_ms: 9, worst_ms: 20, avg_ms: 12, jitter_ms: 2, loss: 0.2,
                 probes: 9, unanswered: 2, samples_ms: [9, 12, 20], recent_ms: 12,
                 recent_loss: 0.1, recent_probes: 9};
const counters = {pkts_in: 3, pkts_out: 4, bytes_in: 5, bytes_out: 6, dropped: 1,
                  pkts_relayed: 2, bytes_relayed: 9};
const link = (n) => ({scheme: 'tcp', dialled: 'tcp://192.0.2.7:9', local: 'tcp://192.0.2.1:9',
  remote: 'tcp://192.0.2.7:' + n, direction: 'inbound', since: 40, quality, counters});
const machine = (n, more) => ({id: id(n), pseudo: 'm' + n, authenticated_id: id(n),
  addresses: ['tcp://192.0.2.7:9'], seen_ago: 3, connected: true, has_key: true,
  is_client_side: false, has_session: true, malformed: 0, rtt_ms: 12, counters,
  transport: 'tcp', address_status: [{uri: 'tcp://192.0.2.7:9', outcome: 'refused',
    detail: 'said no', ago: 4, ms: 3}],
  link: link(1), links: [link(1), link(2)], quality, ...more});
// `updates.status` (`Docs/Architecture/updates.md`), of a machine that runs 0.5.0.
const OFFER = (more) => ({version: '0.5.1', notes: '', source: 'github', unsigned: false,
  signers: [{key_id: id(1), name: 'Ada', accepted: true}, {key_id: id(9), name: '', accepted: false}],
  can_install: true, why: '', reason: '', ...more});
const UPDATES = (more) => ({version: '0.5.0', state: 'proven', reason: '', previous: '0.4.9',
  can_rollback: true, mode: 'manual', owner: 'node', can_restart: true, available: null,
  refused: [], progress: null, busy: '', error: null, blocked: '', blocked_reason: '',
  checked_at: 0, run: 'aaaa', ...more});
// Asked of the machine under test they are refused: nothing installs versions there.
const UPDATED = {'updates.keys': {}, 'updates.status': {}};
const member = (n, role, more) => ({key: id(n) + 'ef'.repeat(12), node: id(n), role, name: 'm' + n,
  expires_at: 4e9, committed: false, retired: false, self: false, ...more});
const mine = member(1, 'root', {self: true});
// A network with one of everything the page can say about one.
const NETWORK = {adopted: true, offers: [{net: 'ee'.repeat(32), name: 'other', mark: 'AAAABBBB'}],
  net: 'ff'.repeat(32), name: 'Home', mark: 'QQQQWWWW', epoch: 3, legacy_allowed: true,
  member_days: 30, is_root: true, may_invite: true, banned: false, membership: 1, inviters: 2,
  own: mine, members: [mine, member(2, 'inviter'), member(3, 'retired', {retired: true}),
    member(4, 'member'), member(5, 'provisional', {host: 'garage'})],
  bans: [member(6, 'banned', {expires_at: null})], known: [{node: id(7), name: 'm7'}],
  not_ready: [member(4, 'member')], committed: false,
  unrecognised: [{key: id(8) + 'ef'.repeat(12), node: id(8), name: '', address: 'tcp://192.0.2.7:9', at: 5}]};
function everything(op, result){
  if(op === 'members.status') return NETWORK;
  if(op === 'invite.list') return {invitations: ['placed', 'used', 'completed', 'withdrawn', 'odd'].map(
    (status, n) => ({id: id(n), form: n % 2 ? 'long' : 'short', label: n ? 'for ' + n : '', status,
      expires_at: 4e9, subject: status === 'used' ? id(n) : '', name: 'm' + n, hosts: [id(1)]}))};
  if(op === 'invite.hosts') return {total: 30, hosts: [
    {...member(2, 'inviter'), office: true, addresses: ['tcp://192.0.2.7:9']},
    {...member(4, 'member'), office: false, ticked: true, addresses: []}]};
  if(op === 'join.status') return {ok: false, running: false, connected: null, node: id(2), why: 'unreachable',
    detail: 'said no', network: 'Home', mark: 'QQQQWWWW', tried: [
      {uri: 'tcp://192.0.2.7:9', why: 'refused', detail: 'said no'},
      {uri: 'tcp://192.0.2.8:9', why: 'odd', detail: 'odd'}]};
  if(op === 'node.state') return Object.assign(result, {
    link_count: 3, node_count: 2, relay_capable: true,
    topology: {direct: [machine(1), machine(2)],
               routed: [machine(3, {via: id(1), connected: false}), machine(4, {via: null})]},
    peers: [machine(1), machine(2)],
    listening: ['tcp://192.0.2.1:9000', 'udp://192.0.2.1:9001'],
    own_addresses: ['tcp://192.0.2.1:9000'], advertised: ['tcp://192.0.2.1:9000'],
    recent: [{at: 1, kind: 'link', text: 'link up', count: 4,
              said: {text: {cause: 'did_link_up', with: {node: 'm1'}}}}],
    handshake_refusals: [{reason: 'no key', peer: id(5), count: 3, at: 4}],
    trust: {standing: 'member', chain_length: 2, anchor: id(6), issuer: id(7),
            expires_at: 5, seconds_left: 50, renewing: true, roots: 1, root_ids: [id(8)],
            revoked: 1},
    abuse: {limit: 32, nodes: [{node: id(9), refused: true, seconds_left: 600, faults: 32,
      limit: 32, reason: 'it sent frames that cannot be read', at: 4,
      said: {reason: {cause: 'fault_unreadable', with: {}}}},
      {node: id(5), refused: false, seconds_left: 0, faults: 1, limit: 32, reason: '', at: 4}]},
    alerts: {count: 2, unread: 1, worst: 'error', max: 64, alerts: [
      {key: 'k1', level: 'error', title: 'broken', detail: 'why', at: 1, first_at: 1, last_at: 2,
       count: 3, seen: false, text: 'broken', source: 'core', summary: 'broken',
       said: {summary: {cause: 'alert_failed', with: {what: 'store'}},
              detail: {cause: 'no_restart', with: {why: {cause: 'restart_no_script', with: {path: '/x'}}}}}},
      {key: 'k2', level: 'warning', title: 'odd', detail: 'why', at: 1, first_at: 1, last_at: 2,
       count: 1, seen: true, text: 'odd', source: 'core', summary: 'odd'}]},
    apps: [{id: 'chat', name: 'Chat', path: '/chat', description: 'd', app_id: 'aa',
            installed: true, enabled: true, running: true, grants: [], permissions: [],
            error: 'e'}],
    broken: [{what: 'store', why: 'gone', name: 'store', error: 'gone'}],
    mlo: {active: true, always: false, awake: true, awake_sources: ['console'], skew_ms: 30,
          drop_percent: 10, bounds_ms: {fast_min: 1, fast_max: 2, slow_min: 3, slow_max: 4},
          waiting: [{node: id(2), retry_in: 5, state: 'seeking', reason: 'x'}],
          bundles: [{node: id(1), state: 'active', reorder_ms: 4, spread_ms: 5, links: [
            {uri: 'tcp://192.0.2.7:1', scheme: 'tcp', rtt_ms: 1, loss: 0.1, benched: false,
             interval_ms: 9},
            {uri: 'udp://192.0.2.7:1', scheme: 'udp', rtt_ms: 2, loss: 0.3, benched: true,
             interval_ms: 9}]}]},
    restart_needed: ['listen', 'odd'], can_restart: true, restart_blocked: '',
    reachable: {ok: true, why: 'internet'},
  });
  if(op === 'node.list') return {items: [machine(1), machine(2, {pseudo: ''})], total: 45};
  if(op === 'updates.keys') return {keys: [
    {key_id: id(1), name: 'Ada', from: 'release'}, {key_id: id(2), name: 'Bob', from: 'operator'},
    {key_id: id(3), name: '', from: 'operator'}]};
  if(op === 'updates.status') return UPDATES({state: 'rolled_back', reason: 'odd',
    refused: [{version: '0.5.1', reason: 'odd', at: 1}], blocked: 'x', blocked_reason: 'odd',
    error: {code: 'install', reason: 'odd', at: 1},
    available: OFFER({notes: 'news', why: 'x', reason: 'odd', can_install: true})});
  if(op === 'packages.subscriptions') return {subscriptions: [
    {id: id(5), name: 'tool', kind: 2, auto: true, quorum: 2, agreeing: 1,
     package: {id: id(6), version: '1.0', signer_id: id(1), kind: 'app'}},
    {id: id(7), name: 'other', kind: 2, auto: false, quorum: 1, agreeing: 0, package: null}]};
  if(op === 'packages.publishers') return {publishers: [
    {id: id(1), key: 'k', name: 'p', endorsed: true, code: false, added: 5},
    {id: id(2), key: 'k', name: '', endorsed: false, code: false, added: 5}]};
  if(op === 'trace.status') return {status: {running: true, events: 4, capacity: 5, dropped: 2,
      started_at: 1, seconds_left: 9},
    summary: {window_seconds: 3, bytes_in: 1, bytes_out: 2, bits_per_second: 4000,
      rows: [{direction: 'in', type: 'PING', packets: 3, bytes: 4, bytes_per_second: 5}]}};
  if(op === 'logs.status') return Object.assign(result, {running: true, records: 3, blocks: 1,
    held_by: ['operator', 'someone'], dropped: 4, ratio: 3, used_bytes: 9});
  if(op === 'logs.sources') return {sources: ['node', 'app']};
  if(op === 'logs.query' || op === 'logs.since') return Object.assign(result, {records: [
    {seq: 1, at: 2, level: 'warning', source: 'node', message: 'line', text: 'line',
     fields: {who: 'x'}}], next: 1, run: 'r'});
  if(op === 'pseudo.search') return {results: [{id: id(1), pseudo: 'm1', name: 'm1'}],
                                     matches: [{id: id(1), pseudo: 'm1', name: 'm1'}]};
  if(op === 'transports.options') return {persisted: true, transports: [
    {scheme: 'tcp', options: [
      {name: 'nodelay', label: 'no delay', kind: 'bool', help: 'help', value: true, default: true},
      {name: 'mode', label: 'mode', kind: 'choice', help: 'help', value: 'a', choices: ['a', 'b']},
      {name: 'size', label: 'size', kind: 'int', help: 'help', value: 4, min: 1, max: 9,
       unit: 'kB', placeholder: '4', restart: true}]},
    {scheme: 'udp', options: []}]};
  if(op === 'config.get') return Object.assign(result, {path: '/etc/x', problems: ['bad line', 'worse'],
    problems_said: [null, {setting: 'listen', cause: 'want_least', with: {low: 4}}],
    revision: 'r1', restart_needed: ['listen']});
  return null;
}

// Every value a node chose, with markup on the end of it. `numbers` too: a
// count is only a number because the node said so.
const PWN = '"\'><img class="pwn" src="x" onerror="window.PWNED=1"><b class="pwn">';
function poison(value, numbers){
  if(typeof value === 'string') return value + PWN;
  if(typeof value === 'number' && numbers) return value + PWN;
  if(Array.isArray(value)) return value.map((item) => poison(item, numbers));
  if(value && typeof value === 'object')
    return Object.fromEntries(Object.entries(value).map(([key, item]) =>
      // The name of a sentence is looked up, never shown: with markup on its end
      // it would be no name at all, and what goes with it would not be tried.
      [key, key === 'cause' ? item : poison(item, numbers)]));
  return value;
}

const PERMISSION = {name: 'network', title: 'talk', level: 'dangerous', description: 'd',
  parent: null, why: 'w', asked: true, granted: false, explicit: null};
const APPS = {
  'apps.permissions': {apps: [
    {app_id: 'aa', name: 'chat', title: 'Chat', version: '', source: 'builtin', description: 'd',
     manifest: true, permissions: [PERMISSION]},
    {app_id: 'xx', name: 'tool', title: 'tool', version: '1', source: 'attached',
     description: 'd', manifest: true, token: true, mods: [{op: 'node.state', phase: 'after'}],
     attached: {version: '1', connected: true, own: true, proven: true, since: 3},
     permissions: [PERMISSION]}]},
  'apps.api': {connector: {host: '127.0.0.1', port: 9}, address: '127.0.0.1:9', endpoints: [
    {kind: 'node', op: 'node.state', summary: 's', params: [], changes: true, reach: 'local',
     background: true, permission: 'readstate', apps: false, tool: 'node_state',
     modded_by: 'tool', path: '/x', method: 'POST'}]},
};

const SCENARIOS = {
  // S67. Whatever a driven machine says is text, on every screen.
  async hostile(page){
    Object.assign(far.answer, APPS, UPDATED);
    let round = false;
    await page.route('**/api/store/installed**', (route) => route.fulfill({json: poison(
      {total: 1, items: [{app_id: 'zz', name: 'tool', version: '1', publisher: id(1),
       publisher_name: 'p', running: true, size: 4, path: '/x', description: 'd'}]}, round)}));
    for(const numbers of [false, true]){
      round = numbers;
      far.edit = (op, result) => {
        // What it can do is a list of names to compare, not something shown.
        if(op === 'control.catalogue' || op === 'control.changes') return null;
        return poison(everything(op, result) || result, numbers);
      };
      await goFar(page);
      const clean = async (where) => {
        const bad = await page.evaluate(() => ({
          markup: [...document.querySelectorAll('.pwn')].map((el) =>
            (el.closest('[id]') || {}).id).slice(0, 5),
          ran: window.PWNED || 0,
          links: [...document.querySelectorAll('a[href]')].map((a) => a.href)
            .filter((href) => !/^(https?|blob):/.test(href))}));
        check((numbers ? 'numbers, ' : '') + where,
              !bad.markup.length && !bad.ran && !bad.links.length, bad);
      };
      let seen = 0;
      for(const screen of SCREENS){
        await at(page, screen);
        await page.evaluate(() => document.querySelectorAll('#main details')
          .forEach((block) => { block.open = true; }));
        await page.waitForTimeout(350);
        await clean(screen);
        if((await page.locator('#main').innerText()).includes('class="pwn"')) seen++;
      }
      check('it was painted at all', seen > 7, seen);
      await at(page, 'machines');
      await page.fill('#pseudo-search', 'm1');
      await page.waitForTimeout(500);
      await clean('looking for a name');
      await page.locator('#active-list button:has-text("Open")').first().click();
      await page.waitForTimeout(500);
      await clean('a machine');
      await page.evaluate(() => document.querySelectorAll('dialog[open]')
        .forEach((dialog) => dialog.close()));
      await at(page, 'apps');
      await page.locator('[data-perm-open]').first().click();
      await page.waitForTimeout(300);
      await clean('an app\'s permissions');
      await page.evaluate(() => document.querySelectorAll('dialog[open]')
        .forEach((dialog) => dialog.close()));
      await at(page, 'home');
      await page.click('#map-open');
      await page.waitForTimeout(500);
      await clean('the map');
      await page.evaluate(() => document.querySelectorAll('dialog[open]')
        .forEach((dialog) => dialog.close()));
      // And repainted: a value with a quote in its name used to stop the page.
      await page.evaluate(() => tick(false));
      await page.waitForTimeout(300);
      await clean('a second reading');
      await page.evaluate(() => CONTEXT.set('', ''));
      await page.waitForFunction(() => !!STATE);
    }
  },

  // A14. What was typed, shown or said about one machine stays with it.
  async left(page){
    await goFar(page);
    const secrets = {'advanced/publishing': ['program-key-name', 'program-key-text', 'store-name'],
                     'settings': ['pw-current', 'pw-new', 'pseudo-input'],
                     'machines/add/invite': ['invite-address', 'invite-label'],
                     'machines/add/use': ['join-text'],
                     'advanced/trust': ['revoke-node']};
    const typed = [];
    for(const [screen, ids] of Object.entries(secrets)){
      await at(page, screen);
      for(const field of ids){
        if(!(await page.locator('#' + field).count())) continue;
        typed.push(field);
        await page.evaluate((name) => { document.getElementById(name).value = 'typed for garage'; },
                            field);
      }
    }
    check('there was something to forget', typed.length > 6, typed);
    await page.evaluate(() => {
      setMessage('publisher-status', 'about garage'); setMessage('update-status', 'about garage');
      $('update-apply').hidden = false; $('modal').showModal();
      confirmHere({title: 'Forget it?', lines: []}).then((yes) => { window.ANSWER = yes; });
    });
    await page.evaluate((node) => CONTEXT.set(node, 'attic', ['manage']), OTHER);
    await page.waitForFunction(() => !!STATE);
    const left = await page.evaluate((ids) => ids.filter((name) =>
      document.getElementById(name).value === 'typed for garage'), typed);
    check('nothing typed is left', left.length === 0, left);
    check('nor what was said', !(await page.evaluate(() =>
      document.querySelector('#main').textContent)).includes('about garage'));
    check('nor the button to install it', await page.evaluate(() => $('update-apply').hidden));
    check('nor a window about it', await page.locator('dialog[open]').count() === 0);
    check('a question about the last one is answered no',
          await page.evaluate(() => window.ANSWER) === false);
    // The yes that was on its way when the page moved on.
    check('and so is a yes that crosses the switch', await page.evaluate((node) => {
      const asked = confirmHere({title: 'Forget it?', lines: []});
      $('confirm-ok').click();
      CONTEXT.set(node, 'garage', ['manage']);
      return asked;
    }, FAR) === false);
    // This browser's own choices are not that machine's.
    await page.evaluate(() => { document.getElementById('pref-theme').value = 'dark'; });
    await page.evaluate(() => CONTEXT.set('', ''));
    check('but what belongs to this browser stays',
          await page.evaluate(() => document.getElementById('pref-theme').value) === 'dark');
  },

  // Another language: what the node names is said by the page, what it does not
  // is shown as it came, and nobody else's app speaks with our words.
  async words(page){
    check('the page is in French', await page.evaluate(() => LANG) === 'fr');
    const link = {cause: 'did_link_up', with: {node: 'grenier'}};
    const lines = [
      {text: 'link up with grenier', said: {text: link}},
      {text: 'a newer sentence', said: {text: {cause: 'did_something_new', with: {}}}},
      {text: 'half known', said: {text: {cause: 'did_refused', with: {why: {cause: 'no_such'}}}}},
      {text: 'an older node says this'},
      {text: 'not a sentence', said: {text: {cause: ['did_link_up']}}},
      {text: 'no names', said: 7}];
    far.edit = (op, result) => op === 'node.state' ? Object.assign(result, {
      recent: lines.map((row) => ({at: 1, kind: 'link', count: 1, ...row})),
      activity: [{name: 'state-writer', what: 'writes', wakes_on: 'dirty', runs: 1, idle_for: 90061},
                 {name: 'new-job', what: 'does a new thing', wakes_on: 'now', runs: 1, idle_for: null}],
      apps: [{id: 'chat', name: 'Chat', path: '/chat', description: 'Messaging', app_id: 'aa',
              installed: true, enabled: true, running: true, error: '',
              permissions: [{name: 'network', level: 'normal', granted: true},
                            {name: 'log', level: 'normal', granted: false}]}]}) : null;
    const ask = (name, why, granted) => ({name, title: 'title of ' + name, level: 'normal', why,
      description: 'about ' + name, granted});
    far.answer['apps.permissions'] = {apps: [
      {app_id: 'aa', name: 'chat', title: 'Chat', source: 'builtin', description: 'Messaging',
       permissions: [ask('network', 'Its messages.', true), ask('log', 'It says.', false)]},
      {app_id: 'xx', name: 'chat', title: 'Not the chat', source: 'attached',
       description: 'my own words',
       permissions: [ask('network', 'because I want to', true),
                     ask('brand.new', 'for a new reason', true)]}]};
    await goFar(page);
    await at(page, 'advanced/diagnostics');
    await page.waitForTimeout(300);
    const feed = await page.locator('#feed-list .what').allTextContents();
    check('the feed', JSON.stringify(feed) === JSON.stringify(['Connectée à grenier',
      'a newer sentence', 'half known', 'an older node says this', 'not a sentence', 'no names']),
      feed);
    const jobs = await page.locator('#activity-rows').textContent();
    check('the jobs', jobs.includes('Enregistre sur le disque') && !jobs.includes('dirty') &&
          jobs.includes('does a new thing'), jobs);
    check('how long, in French', jobs.includes('1j 1h'), jobs);
    await at(page, 'apps');
    await page.waitForTimeout(300);
    const tile = await page.locator('.app-tile').first().innerText();
    check('one of two is one', tile.includes('1 autorisation accordée sur 2'), tile);
    check('what the app is for', tile.includes('Messages, messages vocaux'), tile);
    const dialog = async (app) => {
      await page.evaluate((id) => openPermissions(id), app);
      await page.waitForTimeout(150);
      const said = await page.locator('#perm-dialog').innerText();
      await page.evaluate(() => $('perm-dialog').close());
      return said;
    };
    const mine = await dialog('aa');
    check('ours is said in our words', mine.includes('Messages, messages vocaux') &&
          mine.includes('Ses messages passent par le réseau'), mine);
    const theirs = await dialog('xx');
    check('theirs in theirs', theirs.includes('my own words') && theirs.includes('Not the chat') &&
          theirs.includes('because I want to') && !theirs.includes('messages vocaux') &&
          !theirs.includes('Ses messages'), theirs);
    check('a permission is ours whoever asks', theirs.includes('Échanger des messages') &&
          theirs.includes('title of brand.new') && theirs.includes('about brand.new'), theirs);
    // A refusal, by its name; one without says what it came with.
    const refused = (reply) => page.evaluate((said) => refusalText(said), reply);
    check('a refusal', await refused({error: 'x', detail: {cause: 'no_restart',
      with: {why: {cause: 'restart_no_program', with: {}}}}}) ===
      "Rien ne relancerait le programme de cette machine\u00a0: Le Python qui l'exécute est introuvable.",
      await refused({error: 'x', detail: {cause: 'no_restart',
        with: {why: {cause: 'restart_no_program', with: {}}}}}));
    check('one nobody named', await refused({error: 'as it came', detail: {cause: 'nope'}}) === 'as it came');
    check('a name that is no name', await refused({error: 'as it came',
      detail: {cause: '__proto__', with: {}}}) === 'as it came');
    far.answer['config.get'] = {available: true, path: '/etc/x', revision: 'r', settings: [
      {name: 'listen', kind: 'text', value: 'a', editable: true, help: 'in English'},
      {name: 'from_later', kind: 'text', value: 'a', editable: true, help: 'a setting to come'}],
      problems: ['listen: at least 4', 'odd'],
      problems_said: [{setting: 'listen', cause: 'want_least', with: {low: 4}}, null]};
    await at(page, 'advanced/config');
    await page.waitForTimeout(400);
    const form = await page.locator('#main').innerText();
    check('a setting', form.includes('Adresse où accepter les connexions') &&
          !form.includes('in English'), form);
    check('one to come', form.includes('from later') && form.includes('a setting to come'), form);
    check('what is wrong with it',
          form.includes('Adresse où accepter les connexions\u00a0: 4 au minimum') &&
          form.includes('odd'), form);
  },

  // The machine a control acts on is named by the strip and by the question.
  async named(page){
    far.edit = (op, result) => op === 'node.state'
      ? Object.assign(result, {can_restart: true}) : null;
    await goFar(page);
    check('the strip names it', (await text(page, '#ctx-bar')).includes('You are acting on:') &&
      (await text(page, '#ctx-bar')).includes('garage'), await text(page, '#ctx-bar'));
    far.answer['node.restart'] = {restarting: true};
    await at(page, 'settings');
    await page.click('[data-part="restart"] button');
    const question = await page.locator('#confirm-dialog').innerText();
    check('so does the question', question.includes('garage') &&
          question.includes(FAR.slice(0, 6)), question);
    await page.click('#confirm-cancel');
    check('and no is no', sent('node.restart').length === 0);
  },

  // S70. One build of the console served by one machine, another driving it.
  async build(page){
    far.edit = (op, result) => op === 'node.state'
      ? Object.assign(result, {version: '0.4.78'}) : null;
    let loads = 0;
    page.on('framenavigated', (frame) => { if(frame === page.mainFrame() && !frame.url().includes('#')) loads++; });
    await goFar(page);
    await page.waitForTimeout(2500);
    // Its own answers carry its build, which is not the one this page came from.
    await page.route('**/api/fleet/state**', (route) =>
      route.fulfill({json: {build: 'another', proto: 1, sections: {}}}));
    await page.evaluate(() => { NEEDS_GRANT.length = 0; return FEED.read('/api/fleet/state', {}); });
    await page.waitForTimeout(800);
    check('driving an older one does not load the page again', loads === 0, loads);
    check('and it is still driven', await page.evaluate(() => CONTEXT.node) === FAR);
    // A page that only follows the choice loads itself again, once.
    const other = await page.context().newPage();
    await drive(other);
    await other.goto(new URL('/node', url).href);
    await other.waitForTimeout(500);
    let again = 0;
    other.on('load', () => { again++; });
    await other.evaluate((node) => { setTimeout(() => CONTEXT.set(node, 'garage', ['manage']), 0); }, FAR);
    await other.waitForTimeout(2500);
    check('another page is loaded again, once', again === 1, again);
    check('and follows', await other.evaluate(() => CONTEXT.node) === FAR);
    await other.close();
  },

  // C12, and what the driven machine says of itself.
  async standing(page){
    far.answer['node.restart'] = {restarting: true};
    let needed = ['listen', 'no_udp'];
    let state = {}, net = NETWORK;
    far.edit = (op, result) => op === 'members.status' ? net : op === 'node.state'
      ? Object.assign(result, {restart_needed: needed, can_restart: true, running: true}, state) : null;
    await goFar(page);
    for(const screen of ['home', 'apps', 'advanced/trust']){
      await at(page, screen);
      check('restart needed is said on ' + screen, await page.locator('#restart-bar').isVisible());
    }
    check('and why', (await text(page, '#restart-bar')).includes('Address to accept connections on'),
          await text(page, '#restart-bar'));
    needed = [];
    await page.evaluate(() => tick(false));
    await page.waitForFunction(() => $('restart-bar').hidden, null, {timeout: 5000});
    check('until it is not', true);
    await at(page, 'home');
    const reach = async (said) => {
      state = {reachable: said, relay_capable: false};
      await page.evaluate(() => tick(false));
      await page.waitForTimeout(300);
      return page.evaluate(() => $('reach-card').hidden ? null
        : $('reach-answer').textContent + '|' + $('reach-why').textContent);
    };
    check('reachable', (await reach({ok: true, why: 'internet'})).startsWith('Yes|A machine'));
    check('not reachable', (await reach({ok: false, why: 'no_network'})).startsWith('Not directly|It is'));
    check('not known', (await reach({ok: null, why: 'unproven'})).startsWith('Not known yet|No machine'));
    check('a word this page does not know is not shown',
          await reach({ok: false, why: 'constructor'}) === 'Not directly|');
    check('a machine too old to say is not made to', await reach(undefined) === null);
    // One sentence, one button.
    const head = async (more, inside) => {
      state = more; net = inside || NETWORK;
      await page.evaluate(() => Promise.all([tick(false), loadNet()]));
      await page.waitForTimeout(300);
      return page.evaluate(() => $('home-state').textContent + '|' +
        ['home-go', 'home-other'].filter((id) => !$(id).hidden)
          .map((id) => $(id).textContent).join('|'));
    };
    const root = {standing: 'root'}, none = {standing: 'none'};
    const outside = {adopted: false, offers: [], known: [], is_root: false, may_invite: false};
    const alone = {...NETWORK, members: [mine], own: mine};
    const online = {node_count: 2, trust: none};
    for(const [name, more, wanted, inside] of [
      ['connected', {node_count: 3, trust: root}, 'Connected to 3 machines|Add a machine'],
      ['one', {node_count: 1, trust: root}, 'Connected to 1 machine|Add a machine'],
      ['stopped', {running: false, trust: root}, 'Problem: this machine is stopped|Restart'],
      ['expired', {trust: {standing: 'expired'}},
       'Problem: the network no longer accepts this machine|Use an invitation', outside],
      ['none', {trust: none}, 'Not in a network yet|Use an invitation|Create your network', outside],
      // Version 1 lets nobody in any more: a network comes first, once.
      ['version 1', {node_count: 3, trust: root}, 'Connected to 3 machines|Create your network', outside],
      ['version 1, not its root', {node_count: 3, trust: {standing: 'member'}},
       'Connected to 3 machines|See this network', {...outside, other_root: id(2)}],
      ['asked to choose', {trust: none}, 'Which network is yours?|Choose',
       {...outside, offers: NETWORK.offers}],
      // Its other machines may be on the local network: no Internet is no reason.
      ['first machine', {node_count: 0, trust: none, network: {internet: false}}, 'Your network is ready|Invite a machine', alone],
      ['may not invite', online, 'Connected to 2 machines|See this network',
       {...NETWORK, is_root: false, may_invite: false}],
      ['banned', online, 'Problem: this machine is banned from its network|See this network', {...NETWORK, banned: true}],
      ['membership over', online, 'Problem: the network no longer accepts this machine|See this network',
       {...NETWORK, membership: null, legacy_allowed: false}],
      ['offline', {node_count: 0, trust: root, network: {internet: false}},
       'Problem: no internet connection|Check again'],
      ['alone', {node_count: 0, trust: root, network: {internet: true}},
       'Not connected to any machine|Add a machine'],
    ]){
      const said = await head(more, inside);
      check('home: ' + name, said === wanted, said);
    }
    // Let in on one machine's word: which one is said.
    await head(online, {...NETWORK, own: {...mine, role: 'provisional', host: 'attic'}});
    check('home: whose word it rests on', (await text(page, '#home-lede')).includes('attic'),
          await text(page, '#home-lede'));
    // A machine from before these networks is sent to its updates, and no command
    // it does not have is offered.
    far.edit = (op, result) => op === 'node.state' ? Object.assign(result, {running: true, trust: none}) : null;
    far.refuse['members.status'] = 'no such operation'; far.refusal = {code: 'not_found'};
    await page.evaluate(() => Promise.all([tick(false), loadNet()]));
    check('home: too old', (await page.evaluate(() => $('home-go').textContent)) === 'Updates' &&
          (await text(page, '#home-lede')).includes('Update it first'),
          await page.evaluate(() => [NET_OLD, NET, STATE.trust, NET_ERROR, $('home-state').textContent]));
    await at(page, 'machines/add/invite');
    check('nothing to press on a machine too old', await page.locator('#add-too-old').isVisible() &&
          !(await page.locator('#add-choices').isVisible()) && !(await page.locator('#add-invite').isVisible()));
  },

  // A17, A19. A success is said after the node said yes, and never otherwise.
  async refused(page){
    Object.assign(far.answer, UPDATED);
    far.edit = (op, result) => ['node.state', 'updates.keys', 'updates.status', 'members.status',
      'packages.publishers', 'packages.subscriptions'].includes(op)
      ? everything(op, result) : null;
    ['trust.forgive', 'trust.untrust', 'trust.revoke',
     'updates.untrust', 'alerts.ack', 'alerts.drop', 'network.balance', 'node.restart',
     'packages.subscribe', 'packages.untrust', 'packages.endorse', 'pseudo.set', 'trace.set']
      .forEach((op) => { far.refuse[op] = 'garage says no to ' + op; });
    await goFar(page);
    const answered = async (name, screen, selector, op) => {
      await at(page, screen);
      await page.evaluate(() => $$('#toasts .toast').forEach((toast) => toast.remove()));
      const before = sent(op).length;
      const button = page.locator(selector).first();
      await page.evaluate(() => { $('net-v1').open = true; });
      await button.click();
      if(await page.locator('#confirm-dialog').isVisible()) await page.click('#confirm-ok');
      await page.waitForTimeout(500);
      const said = await page.evaluate(() => ({
        toasts: [...document.querySelectorAll('#toasts .toast')].map((el) =>
          [el.className, el.textContent]),
        lines: [...document.querySelectorAll('#main .msg.error')].map((el) => el.textContent)}));
      check(name + ': asked', sent(op).length > before, op);
      check(name + ': its reason is said', JSON.stringify(said).includes('says no to ' + op), said);
      check(name + ': not a success', !said.toasts.some(([cls]) => /\bok\b/.test(cls)), said);
    };
    await answered('clear a complaint', 'advanced/trust', '[data-forgive]', 'trust.forgive');
    await answered('stop trusting', 'advanced/trust', '#roots-list button, #root-list button', 'trust.untrust');
    await answered('a signing key', 'advanced/publishing', '[data-program-key]', 'updates.untrust');
    await answered('a key of an app', 'advanced/publishing', '[data-unpin]', 'packages.untrust');
    await answered('whether it counts', 'advanced/publishing', '[data-endorse]', 'packages.endorse');
    check('its switch is where it was', await page.locator('[data-endorse]').first().isChecked());
    await answered('an app followed', 'advanced/publishing', '[data-watch-drop]', 'packages.subscribe');
    await answered('an alert seen', 'home', '[data-alert-ack]', 'alerts.ack');
    await answered('restart', 'settings', '[data-part="restart"] button', 'node.restart');
    await answered('a trace', 'advanced/diagnostics', '#trace-start', 'trace.set');
    check('and it is still the machine on screen', await page.evaluate(() => CONTEXT.node) === FAR);
    // The same word from a machine this console has no session on any more.
    far.gone = true; far.refusal = {detail: {no_session: true}};
    await page.click('#trace-start');
    await page.waitForFunction(() => !CONTEXT.node);
    check('a session that is gone is handed back',
          (await text(page, '#toasts')).includes('garage'), await text(page, '#toasts'));
  },

  // Saving settings with what the file was when it was read.
  async revision(page){
    let revision = 'one';
    far.edit = (op, result) => {
      if(op !== 'config.get') return null;
      result.revision = revision;
      result.settings.forEach((row) => {
        if(row.name === 'listen') row.fixed_by_launch = true;
        if(row.name === 'no_udp') row.value = true;
        if(row.name === 'pseudo') row.value = revision === 'one' ? 'garage' : 'changed there';
      });
      return result;
    };
    await goFar(page);
    await at(page, 'advanced/config');
    await page.waitForSelector('#cfg-pseudo');
    check('fixed by the command that started it',
          await page.locator('#cfg-listen').isDisabled());
    check('shown the right way round: no_udp set is UDP off',
          !(await page.isChecked('#cfg-no-udp')));
    far.answer['config.save'] = {applied: ['no_udp'], pending: [], problems: []};
    await page.click('#cfg-no-udp');
    await page.click('#config-save');
    await arrived('config.save', 1);
    await page.waitForSelector('#config-save:not([aria-busy])');    // read again since
    const [first] = sent('config.save');
    check('and sent the way the file has it',
          JSON.stringify(first && first.params) ===
          '{"settings":{"no_udp":false},"revision":"one"}', first);
    // Somebody else wrote the file in between.
    delete far.answer['config.save'];
    far.refuse['config.save'] = 'changed since';
    far.refusal = {code: 'conflict', detail: {revision: 'two',
      conflicts: [{name: 'pseudo', value: 'changed there'}], rejected: ['pseudo: changed']}};
    await page.fill('#cfg-pseudo', 'mine');
    revision = 'two';
    await page.click('#config-save');
    await page.waitForFunction(() =>
      document.getElementById('cfg-pseudo').value === 'changed there');
    check('the form holds what the file says now', true);
    check('and says so', (await text(page, '#config-status')).startsWith('Changed elsewhere'),
          await text(page, '#config-status'));
    // A machine from before revisions is not sent one.
    delete far.refuse['config.save']; far.refusal = null;
    far.answer['config.save'] = {applied: [], pending: [], problems: []};
    revision = undefined;
    await page.click('#config-reload');
    await page.waitForFunction(() => CONFIG_REVISION === '');
    await page.fill('#cfg-pseudo', 'mine');
    const saves = sent('config.save').length;
    await page.click('#config-save');
    await arrived('config.save', saves + 1);
    const last = sent('config.save').pop();
    check('no revision given, none sent back',
          JSON.stringify(last.params) === '{"settings":{"pseudo":"mine"}}', last);
  },

  // Small things that were each a separate defect, on one page.
  async small(page){
    // A10: one press, one window — `noopener` answers null for one that opened.
    check('one window', await page.evaluate(() => {
      let opened = 0;
      const real = window.open; window.open = () => { opened++; return null; };
      ['window', 'tab'].forEach((mode) => { OPEN.set(mode); openLinked('/chat', 'x'); });
      window.open = real; OPEN.set('auto');
      return opened;
    }) === 2);
    // A12: a catalogue that could not be read says nothing about the machine.
    far.refuse['control.catalogue'] = 'not now'; far.refusal = {code: 'unavailable'};
    await goFar(page);
    await page.waitForTimeout(300);
    check('nothing is hidden on a failed reading', await page.evaluate(() =>
      CHANNEL.has('config.profile') && CHANNEL.has('apps.token')));
    delete far.refuse['control.catalogue']; far.refusal = null;
    await page.evaluate(() => CHANNEL.operations());
    check('and it is read again', await page.evaluate(() =>
      CHANNEL.has('apps.token') && !CHANNEL.has('no.such')));
    // A13: the token an app proves itself with is shown when asked for.
    Object.assign(far.answer, APPS, {'apps.token': {token: 'tok-123', host: '127.0.0.1', port: 9}});
    await at(page, 'apps');
    await page.locator('#attached-apps [data-perm-open]').click();
    check('no token before it is asked for', !(await page.locator('#perm-secret').isVisible()));
    await page.click('#perm-token');
    await page.waitForTimeout(200);
    check('the token is there', await text(page, '#perm-secret-text') === 'tok-123');
    await page.click('#perm-close');
    check('and gone with the window', await page.waitForFunction(() =>
      $('perm-secret-text').textContent === '', null, {timeout: 3000})
      .then(() => true, () => false));
    // A17: what happened to an app is a sentence, not a verb with a letter on it.
    far.edit = (op, result) => op === 'node.state' ? Object.assign(result, {
      trust: {standing: 'root', root_ids: [id(8), id(9)], roots: 2},
      abuse: {limit: 32, nodes: [{node: id(9), refused: true, seconds_left: 600, faults: 32,
        limit: 32, reason: 'x', at: 4, said: {reason: {cause: 'fault_unreadable', with: {}}}}]}}) : null;
    await at(page, 'advanced/trust');
    await page.evaluate(() => tick(false));
    await page.waitForTimeout(400);
    const held = await text(page, '#abuse-card');
    check('a refused machine: for how long, and why', held.includes('refused for 10m more') &&
          held.includes('cannot be read') && held.includes('At 32,'), held);
    // A21: the button under a finger survives the next reading.
    await page.evaluate(() => { window.KEPT = document.querySelector('[data-untrust]'); });
    await page.evaluate(() => tick(false));
    await page.waitForTimeout(400);
    check('its button is the same one', await page.evaluate(() =>
      window.KEPT === document.querySelector('[data-untrust]')));
    // A22: a bar let go of where it was is the node's to move again.
    let balance = 50;
    far.edit = (op, result) => op === 'node.state'
      ? Object.assign(result, {transport_balance: balance}) : null;
    await at(page, 'advanced/network');
    await page.evaluate(() => tick(false));
    await page.waitForTimeout(400);
    await page.evaluate(() => {
      const bar = $('balance');
      bar.value = 70; bar.dispatchEvent(new Event('input'));
      bar.value = 50; bar.dispatchEvent(new Event('input'));
      bar.dispatchEvent(new Event('pointerup'));
    });
    balance = 20;
    await page.waitForTimeout(100);
    await page.evaluate(() => { document.activeElement.blur(); tick(false); });
    await page.waitForTimeout(400);
    check('the bar follows the node again', await page.inputValue('#balance') === '20',
          await page.inputValue('#balance'));
    // A20: a trace that is running is followed, whoever started it.
    let events = 1;
    far.answer['trace.status'] = () => ({status: {running: true, events: events++, dropped: 0,
      seconds_left: 60}, summary: {window_seconds: 1, rows: [], bits_per_second: 1}});
    await at(page, 'advanced/diagnostics');
    await page.waitForTimeout(4600);
    const asked = sent('trace.status').length;
    check('followed', asked >= 3, asked);
    await at(page, 'home');
    await page.waitForTimeout(2500);
    check('and let go of on leaving', sent('trace.status').length <= asked + 1);
    // A23: a list longer than the screen scrolls in its own box.
    await at(page, 'advanced/developer');
    check('the list of operations has its own scroll', await page.evaluate(() =>
      getComputedStyle($('api-rows').closest('.long-list') || document.body).overflowY) === 'auto');
    // A7: this console's own session ending is this console's sign-in.
    await page.route('**/api/control', (route) => route.fulfill({status: 401, json: {}}));
    await page.evaluate(() => tick(false));
    await page.waitForSelector('#login:not(.hidden)');
    check('the sign-in page is shown', true);
    const why = () => page.locator('#login-back').isVisible();
    check('with nothing about a restart', !await why());
    // A restart that was waited for ends the session too: that is said.
    await page.evaluate(async () => { await CONTEXT.leave(); RETURNING.EVERY = 100; });
    await Promise.all([page.waitForNavigation(), page.evaluate(() => { waitForReturn({uptime: 500}); })]);
    await page.waitForSelector('#login:not(.hidden)');
    check('after a restart the sign-in page says why', await why());
    await page.unroute('**/api/control');
    await page.fill('#password', password);
    await page.press('#password', 'Enter');
    await page.waitForSelector('#shell:not(.hidden)');
    await page.evaluate(() => { SESSION.clear(); showGate(); });
    check('once', !await why());
  },

  // An address naming a part of the screen ends on that part, although what sits
  // above it is filled in afterwards, and lets go as soon as the person scrolls.
  async landing(page){
    await page.emulateMedia({reducedMotion: 'reduce'});
    const top = () => page.evaluate(() =>
      Math.round(document.querySelector('[data-part="update"]').getBoundingClientRect().top));
    const grow = async () => {
      await page.evaluate(() => {
        const late = document.createElement('div');
        late.style.height = '700px';
        document.querySelector('[data-part="look"]').before(late);
        const below = document.createElement('div');
        below.style.height = '3000px';
        document.querySelector('[data-panel="settings"]').append(below);
      });
      await page.waitForTimeout(200);
    };
    await at(page, 'settings/update');
    await grow();
    const landed = await top();
    check('the part asked for is where the page ends', landed >= 0 && landed < 200, landed);
    await grow();
    check('and stays there', Math.abs(await top() - landed) < 5, await top());
    await page.mouse.move(600, 400);
    await page.mouse.wheel(0, -300);
    await page.waitForTimeout(200);
    const moved = await top();
    check('the person moves it', moved > landed + 200, moved);
    const y = await page.evaluate(() => scrollY);
    await page.evaluate(() => { document.querySelector('[data-panel="settings"]').append(
      Object.assign(document.createElement('p'), {textContent: 'late'})); });
    await page.waitForTimeout(200);
    check('and is not taken back', await page.evaluate(() => scrollY) === y);
  },

  // A restart is waited for, and the page comes back by itself.
  // Installing, going back and who may sign: each asks, names what and where, and
  // says how it ended rather than how it was hoped to.
  async updating(page){
    let doc = UPDATES({available: OFFER()}), uptime = 500;
    far.edit = (op, result) => op === 'updates.status' ? doc
      : op === 'updates.check' ? doc
      : op === 'node.state' ? Object.assign(result, {uptime, can_restart: true}) : null;
    far.answer['updates.status'] = far.answer['updates.check'] = {};
    await goFar(page);
    await page.evaluate(() => { RETURNING.EVERY = 100; UPDATE.EVERY = 100; UPDATE.TRIAL_EVERY = 100; });
    await at(page, 'settings');
    const card = () => text(page, '[data-part="update"]');
    const until = (words) => page.waitForFunction((wanted) =>
      document.querySelector('[data-part="update"]').innerText.includes(wanted), words)
      .then(() => true, () => false);
    check('the version on offer', await until('Version 0.5.1 is available. Signed by Ada.'), await card());
    check('one sentence for the version here', (await card()).includes('NMesh 0.5.0 is installed and works.'));

    // Refused: its reason, and nothing that reads like it is under way.
    far.refuse['updates.install'] = 'an update is already under way';
    await page.click('#update-apply');
    const question = await text(page, '#confirm-dialog');
    check('the question names the version and the machine',
          question.includes('0.5.1') && question.includes('garage'), question);
    check('and who signed', question.includes('Signed by Ada'), question);
    await page.click('#confirm-cancel');
    check('no is no', sent('updates.install').length === 0);
    await page.click('#update-apply');
    await page.click('#confirm-ok');
    check('a refusal is said', await until('an update is already under way'), await card());
    check('and is not a success', !/Downloading|preparing|restarting/.test(await card()) &&
          !(await page.locator('#return-bar').isVisible()), await card());

    // Accepted: progress, the restart, and the page back on its own.
    delete far.refuse['updates.install'];
    far.answer['updates.install'] = {ok: true, installing: '0.5.1'};
    const asked = sent('updates.install').length;
    await page.click('#update-apply');
    doc = UPDATES({busy: 'download', progress: {done: 25, total: 100}, available: OFFER()});
    await page.click('#confirm-ok');
    check('how far it is', await until('Downloading the new version… 25%'), await card());
    check('and nothing else to press meanwhile', !(await page.locator('#update-apply').isVisible()) &&
          !(await page.locator('#update-back').isVisible()));
    const request = sent('updates.install')[asked];
    check('the request names the version', request.params.version === '0.5.1' &&
          request.params.confirm === true && !('unsigned' in request.params), request);
    doc = UPDATES({busy: 'install'});
    check('then prepared', await until('Checking and preparing'), await card());
    doc = UPDATES({busy: 'restart'});
    await page.waitForFunction(() => !$('return-bar').hidden);
    check('it waits by name', /garage.* is restarting/.test(await text(page, '#return-bar')),
          await text(page, '#return-bar'));
    doc = UPDATES({run: 'bbbb', state: 'rolled_back', reason: 'it never got back on the mesh',
      said: {reason: {cause: 'up_no_network', with: {}}},
      refused: [{version: '0.5.1', reason: 'it never got back on the mesh', at: 1}]});
    uptime = 1;
    check('it came back as it was, and says why', await until(
      'Version 0.5.1 was taken off and NMesh 0.5.0 put back. It never found the network again.'),
      await card());
    check('drawn as a problem', await page.locator('#update-state.error').count() === 1);

    // A trial ends by itself, minutes later: so does what the page says of it.
    doc = UPDATES({version: '0.5.1', state: 'trial', run: 'cccc'});
    await page.click('#update-check');
    check('on trial', await until('NMesh 0.5.1 has just been installed and is on trial.'), await card());
    doc = UPDATES({version: '0.5.1', run: 'cccc'});
    check('then proven, with nobody asking', await until('NMesh 0.5.1 is installed and works.'), await card());
    doc = UPDATES();

    // Read before it is trusted: what the publisher wrote is text, never markup.
    const evil = 'src/<img src=x onerror=alert(1)>.py';
    doc = UPDATES({available: OFFER({can_install: false, why: 'no_key', reason: 'x'})});
    far.answer['updates.review'] = {ok: true, reading: '0.5.1'};
    far.answer['updates.changes'] = {version: '0.5.1', files: 3, changes: [
      {path: evil, kind: 'changed', plus: 2, minus: 1, flags: ['sensitive', 'later']},
      {path: 'b', kind: 'added', plus: 4, minus: 0, flags: []}]};
    far.answer['updates.differences'] = {path: evil, text: '+<b>x</b>', cut: true};
    await page.click('#update-check');
    await page.click('#update-read');
    await arrived('updates.review', 1);
    check('the version is named', sent('updates.review')[0].params.version === '0.5.1');
    doc = UPDATES({available: doc.available, review: {version: '0.5.1', current: '0.5.0',
      files: 3, plus: 6, minus: 1, flagged: 1}});
    await page.click('#update-check');
    check('what it changes', await until(evil) && (await card()).includes('decides trust') &&
          (await card()).includes('later'), await card());
    check('and nothing of it is markup', await page.locator('#update-review img').count() === 0);
    await page.click('#update-review-files summary');
    check('its lines, and that there are more', await until('+<b>x</b>') &&
          await page.locator('#update-review-files pre b').count() === 0 &&
          sent('updates.differences')[0].params.path === evil, await card());
    far.answer['updates.changes'] = {version: '0.5.1', files: 3, changes: [
      {path: 'c', kind: 'removed', plus: 0, minus: 1, flags: []}]};
    await page.click('#update-review-more');
    await page.waitForFunction(() => $('update-review-files').childElementCount === 3);
    check('the rest follows', sent('updates.changes').pop().params.at === 2 &&
          !(await page.locator('#update-review-more').isVisible()));
    check('nothing was installed for it', sent('updates.install').length === asked + 1);
    doc = UPDATES();
    await page.click('#update-check');
    await page.waitForFunction(() => $('update-review').hidden);

    // Going back.
    far.answer['updates.rollback'] = {ok: true, version: '0.4.9'};
    await page.click('#update-back');
    const back = await text(page, '#confirm-dialog');
    check('going back asks, by name', back.includes('Go back to version 0.4.9 on') &&
          back.includes('garage'), back);
    await page.click('#confirm-cancel');
    check('and no is no there too', sent('updates.rollback').length === 0);

    // Signed by nobody: said twice, and asked for by name.
    doc = UPDATES({available: OFFER({signers: [], unsigned: true, why: 'unsigned', reason: 'x'})});
    await page.click('#update-check');
    check('nobody signed it', await until('Nobody has signed it.'), await card());
    await page.click('#update-apply');
    check('the question says what that means',
          (await text(page, '#confirm-dialog')).includes('No signature vouches') &&
          await page.locator('#confirm-ok.danger').count() === 1, await text(page, '#confirm-dialog'));
    const last = sent('updates.install').length;
    await page.click('#confirm-ok');
    await arrived('updates.install', last + 1);
    check('and the request says so', (sent('updates.install')[last] || {params: {}}).params.unsigned === true);
    doc = UPDATES({available: OFFER({can_install: false, why: 'no_key',
      reason: 'no key this node accepts has signed this release',
      signers: [{key_id: id(9), name: '', accepted: false}]})});
    await page.click('#update-check');
    check('a version nobody accepted signed is not offered',
          await until('Signed only with keys this machine does not accept') &&
          !(await page.locator('#update-apply').isVisible()), await card());

    // On its own, or not: the switch shows what the node holds.
    far.refuse['updates.mode'] = 'no';
    await page.click('#update-auto');
    await arrived('updates.mode', 1);
    check('a refused switch goes back', await page.waitForFunction(() =>
      !$('update-auto').checked).then(() => true, () => false));
    check('it was asked for', sent('updates.mode')[0].params.mode === 'auto');
    check('and its text says what it takes', (await card()).includes('two different people'));

    // A key that may sign the program.
    far.answer['updates.keys'] = {keys: [{key_id: id(1), name: 'Ada', from: 'release'}]};
    far.answer['updates.trust'] = {ok: true, key_id: id(2)};
    await at(page, 'advanced/publishing');
    await page.fill('#program-key-text', '{"name": "Bob", "key": "abcd"},');
    await page.click('#program-key-go');
    const key = await text(page, '#confirm-dialog');
    check('a key asks, by name', key.includes('signed by Bob') && key.includes('garage') &&
          key.includes('full control'), key);
    await page.click('#confirm-ok');
    await page.waitForFunction((wanted) => $('program-key-status').textContent.includes(wanted), id(2));
    check('the line of its owner is enough', sent('updates.trust')[0].params.key === 'abcd' &&
          sent('updates.trust')[0].params.name === 'Bob');
    check('the one that comes with it stays', await page.locator('[data-program-key]').count() === 0);
    doc = UPDATES({owner: 'system'});
    await page.evaluate(() => refreshProgramKeys());
    check('where root holds them, nothing to fill in',
          !(await page.locator('#program-key-add').isVisible()) &&
          (await text(page, '#program-key-root')).includes('sudo nmeshctl keys'));
  },

  // A machine still at 0.4: no `updates`, and its own way kept for it.
  async older(page){
    let can = true, uptime = 500;
    far.edit = (op, result) => {
      if(op === 'node.state') return Object.assign(result, {version: '0.4.90', uptime});
      if(op !== 'control.catalogue') return null;
      result.modules = result.modules.filter((entry) => entry.module !== 'updates');
      const packages = result.modules.find((entry) => entry.module === 'packages');
      packages.operations = packages.operations.filter((entry) =>
        !['publishers', 'untrust', 'endorse', 'subscriptions'].includes(entry.name));
      if(can) result.modules.push({module: 'releases', operations:
        ['check', 'apply', 'overview', 'untrust'].map((name) => ({name}))});
      return result;
    };
    far.answer['releases.check'] = {available: true, can_apply: true, latest: '0.5.0', current: '0.4.90',
                                    notes: 'news', source: 'release'};
    far.answer['releases.apply'] = {ok: true, applied: '0.5.0', restarting: true};
    far.answer['releases.overview'] = {publishers: [{id: id(1), name: 'Ada', code: true}],
      subscriptions: [{id: id(5), name: 'tool', kind: 'app', package: null},
                      {id: id(6), name: 'nmesh', kind: 'core', package: null}]};
    far.answer['releases.untrust'] = {ok: true};
    await goFar(page);
    await page.evaluate(() => { RETURNING.EVERY = 100; });
    await at(page, 'settings');
    const card = () => text(page, '[data-part="update"]');
    await page.waitForFunction(() => $('update-state').textContent.includes('the old way'));
    check('no switch it does not have', !(await page.locator('#update-auto-row').isVisible()));
    await page.click('#update-check');
    await page.waitForSelector('#update-apply:not([hidden])');
    check('what it found', (await card()).includes('Version 0.5.0 is available.'), await card());
    await page.click('#update-apply');
    check('named too', (await text(page, '#confirm-dialog')).includes('Install version 0.5.0 on') &&
          (await text(page, '#confirm-dialog')).includes('garage'));
    await page.click('#confirm-ok');
    await page.waitForFunction(() => !$('return-bar').hidden);
    check('asked the way it knows', sent('releases.apply')[0].params.version === '0.5.0' &&
          sent('releases.apply')[0].params.confirm === true);
    check('and not another', !far.asked.some((call) => String(call.op).startsWith('updates.')));
    uptime = 1;
    await page.waitForFunction(() => $('return-bar').hidden);
    await at(page, 'advanced/publishing');
    check('no list of keys it has not', !(await page.locator('#program-keys').isVisible()));
    await page.waitForSelector('[data-unpin]');
    check('its apps, not its program', (await page.locator('[data-watch-drop]').count()) === 1);
    check('no switch for what it cannot be told', await page.locator('[data-endorse]').first().isDisabled());
    await page.click('[data-unpin]');
    await page.click('#confirm-ok');
    await arrived('releases.untrust', 1);
    check('a key taken back its way', sent('releases.untrust').length === 1 &&
          sent('packages.untrust').length === 0);
    can = false;
    await page.evaluate((node) => { CONTEXT.set(node, 'attic', ['manage']); }, OTHER);
    await at(page, 'settings');
    await page.waitForFunction(() => $('update-state').textContent.includes('on the machine itself'));
    check('nothing to press where nothing would answer',
          !(await page.locator('#update-check').isVisible()));
  },

  async returning(page){
    far.local = true;
    let uptime = 500;
    far.edit = (op, result) => op === 'node.state'
      ? Object.assign(result, {uptime, can_restart: true}) : null;
    far.answer['node.restart'] = {restarting: true};
    // What the page read at sign-in is the real node's, up for less than the
    // second `uptime` comes back with: it has to have read this one first.
    await page.evaluate(() => tick(false));
    await page.waitForFunction(() => STATE.uptime === 500);
    await page.evaluate(() => { RETURNING.EVERY = 100; window.SAME_PAGE = 1; });
    await at(page, 'settings');
    await page.click('[data-part="restart"] button');
    await page.click('#confirm-ok');
    await page.waitForFunction(() => !$('return-bar').hidden);
    check('it says it is waiting', (await text(page, '#return-bar')).includes('restarting'),
          await text(page, '#return-bar'));
    far.down = true;
    await page.waitForTimeout(500);
    check('and waits', await page.evaluate(() => window.SAME_PAGE) === 1);
    far.down = false;
    await page.waitForTimeout(500);
    check('the same run answering is not it coming back',
          await page.evaluate(() => window.SAME_PAGE) === 1);
    uptime = 1;
    await page.waitForFunction(() => window.SAME_PAGE === undefined, null, {timeout: 8000});
    check('the page was loaded again', true);
    await page.waitForSelector('#shell:not(.hidden)');
    // Another machine's: this page is not its page, so it is read again.
    far.local = false;
    uptime = 500;
    await goFar(page);
    await page.evaluate(() => { RETURNING.EVERY = 100; window.SAME_PAGE = 1; });
    await at(page, 'settings');
    await page.click('[data-part="restart"] button');
    await page.click('#confirm-ok');
    await page.waitForFunction(() => !$('return-bar').hidden);
    uptime = 1;
    await page.waitForFunction(() => $('return-bar').hidden);
    check('another machine is back without a load',
          await page.evaluate(() => window.SAME_PAGE) === 1);
    check('and it is said', (await text(page, '#toasts')).includes('garage'));
  },

  // A15: a change that arrives during a reading is read after it.
  // A18: a list that got shorter shows its last page, not an empty one.
  async readings(page){
    let release = null, count = 0;
    await goFar(page);
    await page.evaluate(() => REFRESH.stop && REFRESH.stop());
    await page.waitForTimeout(300);
    far.edit = (op, result) => {
      if(op === 'node.state') count++;
      if(op === 'node.list') return {items: far.rows, total: far.total};
      return null;
    };
    await page.evaluate(() => { tick(false); tick(false); });
    await page.waitForTimeout(600);
    check('a change during a reading is not lost', count === 2, count);
    count = 0;
    await page.evaluate(() => { tick(true); tick(true); });
    await page.waitForTimeout(600);
    check('the interval is not doubled', count === 1, count);
    far.rows = [machine(1)]; far.total = 45;
    await at(page, 'machines');
    await page.waitForTimeout(300);
    for(let i = 0; i < 2; i++){
      await page.click('#active-pager [data-page="next"]');
      await page.waitForTimeout(200);
    }
    check('third page', (await text(page, '#active-pager')).includes('41'));
    far.edit = (op, result, params) => op === 'node.list'
      ? {items: params.offset ? [] : [machine(1)], total: 5} : null;
    await page.evaluate(() => tick(false));
    await page.waitForTimeout(500);
    check('the machines there are, are shown',
          await page.locator('#active-list tr').count() === 1 &&
          !(await text(page, '#active-list')).includes('No machine'),
          await text(page, '#active-list'));
  },

  // C13: a tab nobody looks at does not hold a stream open.
  async hidden(page){
    const open = () => page.evaluate(() => !!(EVENTS.source || EVENTS.stream || EVENTS.reader ||
                                              EVENTS.running));
    const look = (state) => page.evaluate((value) => {
      Object.defineProperty(document, 'hidden', {configurable: true, get: () => value});
      Object.defineProperty(document, 'visibilityState',
        {configurable: true, get: () => value ? 'hidden' : 'visible'});
      document.dispatchEvent(new Event('visibilitychange'));
    }, state);
    const requests = [];
    page.on('request', (request) => { if(request.url().includes('/api/events')) requests.push(1); });
    await page.waitForTimeout(500);
    check('open while looked at', await open());
    await look(true);
    await page.waitForTimeout(300);
    check('closed while hidden', !(await open()));
    await look(false);
    await page.waitForTimeout(500);
    check('open again', await open() && requests.length >= 1, requests.length);
  },
};

(async () => {
  const browser = await chromium.launch(
    {executablePath: process.env.NMESH_CHROMIUM || undefined});
  try{
    const context = await browser.newContext({locale: scenario === 'words' ? 'fr-FR' : 'en-US',
                                              viewport: {width: 1400, height: 1000}});
    context.setDefaultTimeout(12000);
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.stack || String(error)));
    await drive(page);
    await signIn(page);
    await SCENARIOS[scenario](page);
    check('no script error on the page', errors.length === 0, errors.slice(0, 3));
  }catch(error){ fails++; console.log('FAIL', error.stack || String(error)); }
  finally{ await browser.close(); }
  process.exit(fails ? 1 : 0);
})();

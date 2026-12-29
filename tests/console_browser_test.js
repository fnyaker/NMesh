// The console, driven the way a person drives it: a real browser on a real
// console serving a real node. Run by test_console_browser.py, which gives it
//   node console_browser_test.js <scenario> <url> <password> <spare udp port>
const {chromium} = require(process.env.NMESH_PLAYWRIGHT || 'playwright');
const [scenario, url, password, port] = process.argv.slice(2);

let fails = 0;
function check(name, ok, detail){
  if(!ok) fails++;
  console.log(ok ? 'ok  ' : 'FAIL', name,
              ok || detail === undefined ? '' : JSON.stringify(detail));
}

async function signIn(page){
  await page.goto(url);
  await page.fill('#password', password);
  await page.click('#login-form button[type=submit]');
  await page.waitForSelector('#shell:not(.hidden)');
  // Every tab, not only the ones the simple view keeps.
  await page.evaluate(() => EXPERT.set(true));
  await page.waitForFunction(() => !!STATE);
}

// What a person sees: the screens that are not hidden, and which part of each.
const shown = (page) => page.evaluate(() => {
  const visible = (el) => el.getClientRects().length > 0;
  const panels = [...document.querySelectorAll('section.panel')].filter(visible);
  return panels.map((panel) => [panel.dataset.panel,
    ...[...panel.querySelectorAll('[data-sub]')].filter(visible)
      .map((sub) => sub.dataset.sub)].join('/'));
});

async function openTab(page, section, sub){
  await page.click(`#nav [data-tab="${section}"]`);
  if(sub) await page.click(`section[data-panel="${section}"] [data-subtab="${sub}"]`);
}
const openReach = async (page) => {
  await openTab(page, 'advanced', 'network');
  await page.waitForSelector('#transport-blocks [data-scheme="udp"]');
  await page.evaluate(() => document.querySelectorAll('#transport-blocks details')
    .forEach((block) => { block.open = true; }));
};
const lastToast = async (page) => page.locator('#toasts .toast .t').last().textContent();
const at = (page, hash) => page.evaluate((wanted) => { location.hash = wanted; }, hash)
  .then(() => page.waitForTimeout(50));

const SCENARIOS = {
  async tabs(page){
    const tabs = await page.evaluate(() =>
      [...document.querySelectorAll('section.panel[data-panel]')].map((panel) =>
        [panel.dataset.panel, [...panel.querySelectorAll('[data-subtab]')]
          .map((button) => button.dataset.subtab)]));
    check('four screens and one more', JSON.stringify(tabs.map(([name]) => name)) ===
      '["home","machines","apps","settings","advanced"]', tabs);
    const advanced = tabs.find(([name]) => name === 'advanced')[1];
    check('there are advanced tabs to walk', advanced.length > 5, advanced);
    // Machines has two views and no tabs between them: the list comes first.
    const first = {machines: 'machines/list'};
    const every = tabs.flatMap(([name, subs]) =>
      subs.length ? subs.map((sub) => [name, sub]) : [[name, '']]);
    // A stride coprime with the list visits all of it, never two neighbours.
    const strided = every.map((_, i) => every[(i * 7) % every.length]);
    check('the strided order visits every tab',
          new Set(strided.map(String)).size === every.length);
    const only = advanced.map((sub) => ['advanced', sub]);
    const orders = {forwards: only, backwards: [...only].reverse(),
                    everything: every, strided};
    for(const [order, list] of Object.entries(orders)){
      await openReach(page);
      for(const [section, sub] of list){
        await openTab(page, section, sub);
        const wanted = first[section] || section + (sub ? '/' + sub : '');
        const seen = await shown(page);
        check(order + ': ' + wanted, seen.length === 1 && seen[0] === wanted, seen);
      }
    }
    // Back is a route like any other.
    await openTab(page, 'advanced', 'trust');
    await page.click('section[data-panel="advanced"] [data-subtab="config"]');
    await page.goBack();
    await page.waitForFunction(() => ROUTER.sub === 'trust');
    check('back', String(await shown(page)) === 'advanced/trust');
    // The pair inside a transport block still chooses between its own two views.
    await openReach(page);
    const block = page.locator('#transport-blocks [data-scheme="udp"]');
    for(const view of ['settings', 'status']){
      await block.locator(`[data-view="${view}"]`).click();
      check('transport view ' + view,
        await block.locator('[data-listeners]').isVisible() === (view === 'status'));
      check('still on the network', String(await shown(page)) === 'advanced/network');
    }
  },

  // Bookmarks, guides and the messages of older nodes carry these addresses.
  async moved(page){
    const where = {
      'overview': 'home', 'network': 'machines/list', 'network/peers': 'machines/list',
      'network/join': 'machines/add', 'network/invite': 'machines/add',
      'network/members': 'machines/network', 'network/reach': 'advanced/network',
      'apps/installed': 'apps', 'apps/store': 'apps', 'apps/api': 'advanced/developer',
      'settings/identity': 'settings', 'settings/updates': 'settings',
      'settings/security': 'settings', 'settings/appearance': 'settings',
      'settings/config': 'advanced/config', 'settings/diagnostics': 'advanced/diagnostics',
      'settings/logs': 'advanced/diagnostics', 'settings/advanced': 'advanced/developer',
      'nothing/here': 'home',
    };
    for(const [old, wanted] of Object.entries(where)){
      await at(page, '#machines');
      await at(page, '#' + old);
      const seen = await shown(page);
      check('#' + old, String(seen) === wanted, seen);
    }
    for(const [old, half] of [['network/join', 'add-use'], ['network/invite', 'add-invite']]){
      await at(page, '#home');
      await at(page, '#' + old);
      check('#' + old + ' is the right half', await page.locator('#' + half).isVisible());
    }
    // One long page: the part that was asked for is brought into view, and stays
    // there while the cards above it, hidden until the node answers, appear.
    const top = (part) => page.evaluate((name) => Math.round(document.querySelector(
      '[data-panel="settings"] [data-part="' + name + '"]').getBoundingClientRect().top), part);
    const above = (hidden) => page.evaluate((off) => ['language-card', 'power-card'].forEach(
      (id) => { document.getElementById(id).hidden = off; }), hidden);
    for(const [old, part] of [['settings/updates', 'update'], ['settings/security', 'password']]){
      await at(page, '#home');
      let answer;
      const answered = new Promise((resolve) => { answer = resolve; });
      await page.route('**/api/**', async (route) => { await answered; await route.continue().catch(() => {}); });
      await above(true);
      await at(page, '#' + old);
      const early = await top(part);
      check('#' + old + ' shows its part', early >= 0 && early < 1000, early);
      answer();
      await page.waitForFunction(() => !document.getElementById('power-card').hidden);
      await page.waitForTimeout(100);
      const later = await top(part);
      check('#' + old + ' keeps it there', later >= 0 && later <= Math.max(early, 200) + 2, [early, later]);
      await page.unroute('**/api/**');
    }
    // A person who scrolls is not brought back.
    await page.mouse.move(700, 500);
    await page.mouse.wheel(0, -3000);
    await page.waitForFunction(() => scrollY === 0);
    await above(true);
    await above(false);
    await page.waitForTimeout(100);
    check('and lets go of a person who scrolls', await page.evaluate(() => scrollY) === 0);
    // The simple view does not list Advanced, and an address to it still works.
    await page.evaluate(() => EXPERT.set(false));
    await at(page, '#home');
    check('not listed', !(await page.locator('#nav [data-tab="advanced"]').isVisible()));
    await at(page, '#settings/config');
    check('and reachable', String(await shown(page)) === 'advanced/config');
    check('with its own tab to say where one is',
          await page.locator('#nav [data-tab="advanced"]').isVisible());
  },

  // One block, two halves: the one asked for is the one on show.
  async adding(page){
    await page.evaluate(() => EXPERT.set(false));
    await openTab(page, 'machines');
    await page.click('section[data-panel="machines"] [data-sub="list"] a[href="#machines/add"]');
    const seen = () => page.evaluate(() => ['add-invite', 'add-use', 'join-text']
      .filter((id) => document.getElementById(id).getClientRects().length));
    check('nothing before the choice', (await seen()).length === 0, await seen());
    await page.click('[data-add="invite"]');
    check('inviting', String(await seen()) === 'add-invite', await seen());
    await page.click('[data-add="use"]');
    check('using one', String(await seen()) === 'add-use,join-text', await seen());
    await page.goBack();
    await page.waitForTimeout(100);
    check('back is the other choice', String(await seen()) === 'add-invite', await seen());
    // A machine in no network has nobody to let in: it says what comes first.
    check('a network first', await page.locator('#invite-none').isVisible() &&
          !(await page.locator('#invite-panel').isVisible()));
    await page.click('#invite-create');
    await page.waitForSelector('#net-create-card', {state: 'visible'});
    check('and leads there', String(await shown(page)) === 'machines/network', await shown(page));
  },

  async udp(page){
    await openReach(page);
    const toggle = page.locator('[data-udp-toggle]');
    const field = page.locator('[data-udp-port]');
    const says = (on) => page.waitForFunction((wanted) => {
      const box = document.querySelector('[data-udp-toggle]');
      return box.checked === wanted && !box.disabled;
    }, on, {timeout: 8000}).then(() => true, () => false);
    const bound = () => page.evaluate(async () => (await CHANNEL.call('node.state'))
      .transport_details.find((item) => item.scheme === 'udp').hole_punch.udp_port);
    check('off to begin with', await says(false));
    check('off: the port can be typed', await field.isEnabled());
    check('off: not said to be punching', !(await page.locator(
      '[data-scheme="udp"] [data-summary]').textContent()).includes('hole punching'));
    if(fails) return;
    for(let round = 0; round < 2; round++){
      await field.fill(port);
      await toggle.click();
      check('started: on', await says(true));
      check('started: really bound', await bound() === Number(port), await bound());
      check('started: the port is fixed', await field.isDisabled());
      await toggle.click();
      check('stopped: off', await says(false));
      check('stopped: really closed', await bound() === null, await bound());
      check('stopped: the port can be typed', await field.isEnabled());
    }
    // A refusal puts the switch back where the node has it.
    let refused = false;
    await page.route('**/api/control', (route) => {
      const sent = route.request().postDataJSON() || {};
      if(refused || sent.op !== 'network.udp') return route.fallback();
      refused = true;
      return route.fulfill({status: 409, contentType: 'application/json',
        body: JSON.stringify({v: 1, id: sent.id, ok: false, code: 'conflict',
                              error: 'the port is taken'})});
    });
    await field.fill(port);
    await toggle.click();
    const last = page.locator('#toasts .toast').last();
    await page.waitForSelector('#toasts .toast.danger');
    check('refused: off again', refused && await says(false));
    check('refused: the reason is said', (await last.textContent()).includes('the port is taken'),
          await last.textContent());
    await page.unroute('**/api/control');
    // Bound by something else than this page: the real port, not the default.
    await page.evaluate((wanted) =>
      CHANNEL.call('network.udp', {action:'start', port:Number(wanted)}), port);
    await page.evaluate(() => loadTransportOptions());
    check('shows the port that is really bound', await says(true) &&
          await field.inputValue() === port, await field.inputValue());
    // Its cross stops it: this listener is not one of the transport manager's.
    await page.click('[data-scheme="udp"] [data-remove-listener]');
    await page.click('#confirm-ok');
    check('the cross stops it', await says(false) && await bound() === null);
  },

  // The node may take its time to list the transports: a block opened
  // meanwhile, and the half of it that was chosen, stay as the person left them.
  async slow(page){
    await openReach(page);
    let release;
    const held = new Promise((done) => { release = done; });
    let asked = false;
    await page.route('**/api/control', async (route) => {
      const sent = route.request().postDataJSON() || {};
      if(sent.op === 'transports.options'){ asked = true; await held; }
      return route.fallback();
    });
    const udp = page.locator('#transport-blocks [data-scheme="udp"]');
    await udp.evaluate((block) => { block.open = false; block.dataset.before = '1'; });
    const loading = page.evaluate(() => loadTransportOptions());
    while(!asked) await page.waitForTimeout(20);
    await udp.locator('summary').click();
    await udp.locator('[data-view="settings"]').click();
    release();
    await loading;
    check('it was drawn again', await udp.getAttribute('data-before') === null);
    check('a block opened meanwhile stays open', await udp.evaluate((block) => block.open));
    check('and on the half that was chosen',
          await udp.locator('[data-view="settings"]').getAttribute('aria-selected') === 'true');
  },

  async listeners(page){
    await openReach(page);
    const listening = () => page.evaluate(async () =>
      (await CHANNEL.call('node.state')).listening);
    const cross = page.locator('[data-scheme="tcp"] [data-remove-listener]');
    const dialog = page.locator('#confirm-dialog');
    check('two to begin with', (await listening()).length === 2, await listening());
    await cross.first().click();
    await page.waitForFunction(() =>
      document.querySelectorAll('[data-scheme="tcp"] [data-remove-listener]').length === 1);
    check('one of two goes without a question', !(await dialog.isVisible()));
    const [left] = await listening();

    await cross.first().click();
    await page.waitForTimeout(300);
    check('the last one asks first', await dialog.isVisible());
    check('nothing is closed before the answer', (await listening()).length === 1);
    if(fails) return;
    check('the question names the address',
          (await page.textContent('#confirm-body')).includes(left));
    await page.click('#confirm-cancel');
    await page.waitForTimeout(300);
    check('no means no', (await listening()).length === 1);

    // Gone behind the page's back: the node refuses, and the page says so.
    await page.evaluate(() => document.querySelectorAll('#toasts .toast')
      .forEach((toast) => toast.remove()));
    await page.evaluate(() => { REFRESH.stop(); });
    await cross.first().click();
    await page.evaluate((uri) => CHANNEL.call('network.unlisten', {uri}), left);
    await page.click('#confirm-ok');
    await page.waitForSelector('#toasts .toast');
    check('a refusal is not announced as a success',
          (await lastToast(page)) === 'The listener was not removed', await lastToast(page));
    check('and it is told apart',
          await page.locator('#toasts .toast.danger').count() === 1);
  },

  async config(page){
    const saves = [];
    page.on('request', (request) => {
      const body = request.postDataJSON && request.method() === 'POST'
        ? request.postDataJSON() : null;
      if(body && body.op === 'config.save') saves.push(body.params.settings);
    });
    await openTab(page, 'advanced', 'config');
    await page.waitForSelector('#cfg-pseudo');
    await page.fill('#cfg-pseudo', 'bench');
    await page.click('#config-save');
    await page.waitForFunction(() =>
      !['', 'Saving…'].includes(document.getElementById('config-status').textContent));
    check('only what changed is sent',
          JSON.stringify(saves) === '[{"pseudo":"bench"}]', saves);
    check('and it is taken', await page.evaluate(() =>
      !document.getElementById('config-status').classList.contains('error')),
      await page.textContent('#config-status'));
    // The form is read again after a save: what was just saved is no change.
    await page.waitForFunction(() => CONFIG_FIELDS.some((field) =>
      field.name === 'pseudo' && field.value === 'bench'));
    await page.click('#config-save');
    await page.waitForTimeout(300);
    check('nothing changed, nothing sent', saves.length === 1, saves);
    // Emptying a field is a change, and so is a box.
    await page.fill('#cfg-pseudo', '');
    await page.click('#cfg-mlo-always');
    const was = await page.isChecked('#cfg-mlo-always');
    await page.click('#config-save');
    await page.waitForTimeout(500);
    check('an emptied field and a box are changes',
          saves.length === 2 && saves[1].pseudo === '' &&
          saves[1].mlo_always === was &&
          Object.keys(saves[1]).length === 2, saves);
  },
};

// The same answers, given by both pages that hold a form of ours.
async function login(context){
  for(const path of ['/', '/node']){
    const page = await context.newPage();
    let answer = {};
    await page.route('**/api/login', (route) => route.fulfill(
      {status: answer.status, contentType: 'application/json',
       body: JSON.stringify(answer.body)}));
    await page.goto(new URL(path, url).href);
    await page.waitForSelector('#login:not(.hidden)');
    const says = async (status, body) => {
      answer = {status, body};
      await page.evaluate(() => { document.getElementById('login-error').textContent = ''; });
      await page.fill('#password', 'nope');
      await page.click('#login-form button[type=submit]');
      await page.waitForFunction(() =>
        document.getElementById('login-error').textContent !== '');
      return page.textContent('#login-error');
    };
    const locked = {ok: false, error: 'locked'};
    const cases = [
      [429, {...locked, retry_after: 42}, 'Too many attempts. Try again in 42 seconds.'],
      [429, {...locked, retry_after: 0.4}, 'Too many attempts. Try again in 1 second.'],
      [429, {...locked, retry_after: 61}, 'Too many attempts. Try again in 2 minutes.'],
      [429, {...locked, retry_after: '<b>'},
       'Too many attempts. Wait a moment, then try again.'],
      // a console from before the wait was told
      [429, {error: 'too many attempts, locked out'},
       'Too many attempts. Wait a moment, then try again.'],
      [401, {error: 'invalid password'}, 'invalid password'],
      [500, {}, 'Login failed'],
    ];
    for(const [status, body, wanted] of cases){
      const got = await says(status, body);
      check(path + ' ' + status + ' ' + JSON.stringify(body), got === wanted, got);
    }
    await page.close();
  }
}

(async () => {
  const browser = await chromium.launch(
    {executablePath: process.env.NMESH_CHROMIUM || undefined});
  try{
    const context = await browser.newContext({locale: 'en-US',
                                              viewport: {width: 1400, height: 1000}});
    context.setDefaultTimeout(15000);
    if(scenario === 'login') await login(context);
    else{
      const page = await context.newPage();
      const errors = [];
      page.on('pageerror', (error) => errors.push(String(error)));
      await signIn(page);
      await SCENARIOS[scenario](page);
      check('no script error on the page', errors.length === 0, errors);
    }
  }catch(error){ fails++; console.log('FAIL', error.stack || String(error)); }
  finally{ await browser.close(); }
  process.exit(fails ? 1 : 0);
})();

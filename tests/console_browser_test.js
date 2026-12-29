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
  await openTab(page, 'network', 'reach');
  await page.waitForSelector('#transport-blocks [data-scheme="udp"]');
  await page.evaluate(() => document.querySelectorAll('#transport-blocks details')
    .forEach((block) => { block.open = true; }));
};
const lastToast = async (page) => page.locator('#toasts .toast .t').last().textContent();

const SCENARIOS = {
  async tabs(page){
    const tabs = await page.evaluate(() =>
      [...document.querySelectorAll('section.panel[data-panel]')].map((panel) =>
        [panel.dataset.panel, [...panel.querySelectorAll('[data-subtab]')]
          .map((button) => button.dataset.subtab)]));
    const settings = tabs.find(([name]) => name === 'settings')[1];
    check('there are settings tabs to walk', settings.length > 5, settings);
    await openReach(page);
    const every = tabs.flatMap(([name, subs]) =>
      subs.length ? subs.map((sub) => [name, sub]) : [[name, '']]);
    const only = settings.map((sub) => ['settings', sub]);
    // A stride coprime with the list visits all of it, never two neighbours.
    const strided = every.map((_, i) => every[(i * 7) % every.length]);
    check('the strided order visits every tab',
          new Set(strided.map(String)).size === every.length);
    const orders = {forwards: only, backwards: [...only].reverse(),
                    everything: every, strided};
    for(const [order, list] of Object.entries(orders)){
      await openReach(page);
      for(const [section, sub] of list){
        await openTab(page, section, sub);
        const wanted = section + (sub ? '/' + sub : '');
        const seen = await shown(page);
        check(order + ': ' + wanted, seen.length === 1 && seen[0] === wanted, seen);
      }
    }
    // Back is a route like any other.
    await openTab(page, 'settings', 'security');
    await page.click('section[data-panel="settings"] [data-subtab="logs"]');
    await page.goBack();
    await page.waitForFunction(() => ROUTER.sub === 'security');
    check('back', String(await shown(page)) === 'settings/security');
    // The pair inside a transport block still chooses between its own two views.
    await openReach(page);
    const block = page.locator('#transport-blocks [data-scheme="udp"]');
    for(const view of ['settings', 'status']){
      await block.locator(`[data-view="${view}"]`).click();
      check('transport view ' + view,
        await block.locator('[data-listeners]').isVisible() === (view === 'status'));
      check('still on reachability',
            String(await shown(page)) === 'network/reach');
    }
  },

  async udp(page){
    await openReach(page);
    const toggle = page.locator('[data-udp-toggle]');
    const field = page.locator('[data-udp-port]');
    const says = (text) => page.waitForFunction((wanted) =>
      document.querySelector('[data-udp-toggle]').textContent === wanted, text,
      {timeout: 8000}).then(() => true, () => false);
    const bound = () => page.evaluate(async () => (await CHANNEL.call('node.state'))
      .transport_details.find((item) => item.scheme === 'udp').hole_punch.udp_port);
    check('off: offers to start', await says('Start UDP'), await toggle.textContent());
    check('off: the port can be typed', await field.isEnabled());
    check('off: not said to be punching', !(await page.locator(
      '[data-scheme="udp"] [data-summary]').textContent()).includes('hole punching'));
    if(fails) return;
    for(let round = 0; round < 2; round++){
      await field.fill(port);
      await toggle.click();
      check('started: offers to stop', await says('Stop UDP'));
      check('started: really bound', await bound() === Number(port), await bound());
      check('started: the port is fixed', await field.isDisabled());
      await toggle.click();
      check('stopped: offers to start again', await says('Start UDP'));
      check('stopped: really closed', await bound() === null, await bound());
      check('stopped: the port can be typed', await field.isEnabled());
    }
    // Bound by something else than this page: the real port, not the default.
    await page.evaluate((wanted) =>
      CHANNEL.call('network.udp', {action:'start', port:Number(wanted)}), port);
    await page.evaluate(() => loadTransportOptions());
    check('shows the port that is really bound', await says('Stop UDP') &&
          await field.inputValue() === port, await field.inputValue());
    // Its cross stops it: this listener is not one of the transport manager's.
    await page.click('[data-scheme="udp"] [data-remove-listener]');
    await page.click('#confirm-ok');
    check('the cross stops it', await says('Start UDP') && await bound() === null);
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
    await openTab(page, 'settings', 'config');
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
    await page.click('#cfg-dynamic-address');
    const was = await page.isChecked('#cfg-dynamic-address');
    await page.click('#config-save');
    await page.waitForTimeout(500);
    check('an emptied field and a box are changes',
          saves.length === 2 && saves[1].pseudo === '' &&
          saves[1].dynamic_address === was &&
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

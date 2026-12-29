// Making a network, inviting into it and joining it, driven the way a person drives it, on two real nodes.
// Run by test_console_network.py, which gives it
//   node console_network_test.js <scenario> <password> <host url> <guest url>
// NMESH_SHOTS, a directory, keeps a picture of each step.
const {chromium} = require(process.env.NMESH_PLAYWRIGHT || 'playwright');
const [scenario, password, hostURL, guestURL] = process.argv.slice(2);
const SHOTS = process.env.NMESH_SHOTS;

let fails = 0;
function check(name, ok, detail){
  if(!ok) fails++;
  console.log(ok ? 'ok  ' : 'FAIL', name,
              ok || detail === undefined ? '' : JSON.stringify(detail));
}
const text = async (page, id) => (await page.textContent('#' + id) || '').trim();
const seen = (page, id) => page.waitForSelector('#' + id, {state: 'visible'});

async function signIn(page, url){
  await page.goto(url);
  await page.fill('#password', password);
  await page.click('#login-form button[type=submit]');
  await page.waitForSelector('#shell:not(.hidden)');
  await page.waitForFunction(() => !!STATE && !!NET);
  // Another machine's letters are wider, and so are other languages' words.
  await page.evaluate(() => document.querySelectorAll('.subnav button').forEach(
    (el) => { el.style.letterSpacing = '.06em'; }));
}
// One step, at a desk and on a phone: nothing may stick out of either.
async function look(page, name){
  for(const [kind, width, height] of [['phone', 390, 844], ['desk', 1280, 900]]){
    await page.setViewportSize({width, height});
    await page.waitForTimeout(150);
    const wide = await page.evaluate(() => {
      const most = document.documentElement.clientWidth;
      return [...document.querySelectorAll('section.panel:not([hidden]) *')]
        .filter((el) => el.getClientRects().length && el.getBoundingClientRect().right > most + 1)
        .map((el) => el.tagName + '#' + el.id).slice(0, 5);
    });
    check(name + ' fits on the ' + kind, !wide.length, wide);
    if(SHOTS) await page.screenshot({path: SHOTS + '/' + name + (kind === 'desk' ? '' : '-phone')
                                     + '.png', fullPage: true});
  }
}
const VIEWS = {home: '#home', members: '#machines/network', invite: '#machines/add/invite',
               join: '#machines/add/use'};
async function goTo(page, view){
  await page.evaluate((hash) => { location.hash = hash; }, VIEWS[view]);
  await page.waitForFunction((hash) => location.hash === hash, VIEWS[view]);
}
// Every field, button and box somebody can reach says what it is.
async function named(page, name){
  const bare = await page.evaluate(() => [...document.querySelectorAll(
      'section.panel:not([hidden]) :is(input,select,textarea,button)')]
    .filter((el) => el.getClientRects().length)
    .filter((el) => !(el.getAttribute('aria-label') || el.textContent.trim() ||
      [...(el.labels || [])].some((label) => label.textContent.trim())))
    .map((el) => el.tagName + '#' + el.id));
  check(name + ': everything has a name', !bare.length, bare);
}

async function create(page, look_too){
  // From the first screen, by its own button.
  await goTo(page, 'home');
  await page.click('#home-other');
  await seen(page, 'net-create-card');
  await page.click('#net-create button[type=submit]');
  check('a network needs a name', (await text(page, 'net-create-msg')).includes('name'));
  await page.fill('#net-name', 'Home');
  await page.click('#net-create button[type=submit]');
  check('the key is copied first', (await text(page, 'net-create-msg')).includes('key'));
  if(look_too){ await look(page, 'create'); await named(page, 'create'); }
  await page.check('#net-backup');
  await page.click('#net-create button[type=submit]');
  await seen(page, 'net-card');
  check('it is made', await text(page, 'net-title') === 'Home');
}

const SCENARIOS = {
  async by_code(host, guest){
    await create(host, true);
    const mark = await text(host, 'net-mark');
    check('its mark is eight characters', /^[A-Z0-9]{4} [A-Z0-9]{4}$/.test(mark), mark);

    // Nobody outside can reach this machine: said, with the way out beside it.
    await goTo(host, 'invite');
    await host.click('#invite-short');
    await seen(host, 'invite-problem');
    check('why, and what to do',
          (await text(host, 'invite-problem-text')).includes('Internet'));
    await host.click('#invite-try-lan');
    await seen(host, 'invite-code');
    const code = await text(host, 'invite-code');
    check('groups of four', /^([A-Z0-9]{4} ){5,6}[A-Z0-9]$/.test(code), code);
    check('the same mark', await text(host, 'invite-mark') === mark);
    check('a countdown', /1[45]:\d\d/.test(await text(host, 'invite-left')),
          await text(host, 'invite-left'));
    await host.click('#invite-qr-block summary');
    check('a picture of it', await host.locator('#invite-qr svg').count() === 1);
    await look(host, 'invite'); await named(host, 'invite');
    await host.reload();
    await host.waitForFunction(() => !!STATE && !!NET);
    check('a reload does not bring the code back', !await host.isVisible('#invite-made'));
    check('but it is in the list', await host.locator('[data-withdraw]').count() === 1);

    // On the new machine, with one letter wrong.
    await goTo(guest, 'home');
    await guest.click('#home-go');
    await seen(guest, 'join-text');
    await guest.fill('#join-text', code.slice(0, 9));
    await guest.waitForFunction(() => /missing/.test(document.getElementById('join-read').textContent));
    const wrong = code[2] === 'K' ? 'M' : 'K';
    await guest.fill('#join-text', code.slice(0, 2) + wrong + code.slice(3));
    await seen(guest, 'join-fix');
    check('the right code is offered', await text(guest, 'join-fixed') === code);
    check('and what changed is marked', await guest.locator('#join-fixed mark').count() === 1);
    await look(guest, 'join'); await named(guest, 'join');
    await guest.click('#join-yes');
    await guest.waitForSelector('#join-result .net-mark', {timeout: 60000});
    check('the network and its mark', (await text(guest, 'join-result')).includes('Home') &&
          (await text(guest, 'join-result')).includes(mark), await text(guest, 'join-result'));
    check('the code is gone from the field', await guest.inputValue('#join-text') === '');
    await look(guest, 'joined');

    await goTo(host, 'members');
    await host.waitForFunction(() => document.querySelectorAll('#net-members .who').length === 2,
                               null, {timeout: 20000});
    await look(host, 'network'); await named(host, 'network');
    // Two members and no link would still not be a network of one.
    check('not alone in it', await host.evaluate(() =>
      homeState({...STATE, node_count: 0, network: {internet: true}}).act) === 'add');
    // Banned, then let back.
    await host.click('[data-net-act="ban"]');
    await host.click('#confirm-ok');
    await seen(host, 'net-bans-card');
    check('out of the members', await host.locator('#net-members .who').count() === 1);
    await host.click('[data-net-act="unban"]');
    await host.click('#confirm-ok');
    await host.waitForSelector('#net-bans-card', {state: 'hidden'});
  },

  async by_file(host, guest){
    await create(host, false);
    await goTo(host, 'invite');
    await host.click('#invite-more summary');
    await host.check('#invite-lan');
    await host.fill('#invite-label', '<img src=x onerror="window.PWNED=1">');
    await host.click('#invite-long');
    await seen(host, 'invite-text');
    const [download] = await Promise.all([host.waitForEvent('download'),
                                          host.click('#invite-save')]);
    check('a .nmesh file', download.suggestedFilename().endsWith('.nmesh'));
    await host.waitForSelector('#invite-list [data-withdraw]');
    check('a note is only a note', await host.evaluate(() => !window.PWNED &&
      !document.querySelector('#invite-list img')));

    await goTo(guest, 'home');
    await guest.click('#home-go');
    await guest.setInputFiles('#join-file', await download.path());
    await guest.waitForFunction(() => /complete/.test(document.getElementById('join-read').textContent));
    // Taken back before it was used: the new machine is told so.
    await host.click('[data-withdraw]');
    await host.waitForSelector('#invite-list [data-withdraw]', {state: 'detached'});
    await guest.click('#join-go');
    await guest.waitForSelector('#join-result .notice.danger', {timeout: 60000});
    check('told why, and what to do',
          (await text(guest, 'join-result')).includes('Ask for a new one'),
          await text(guest, 'join-result'));

    // A second one works; then the machine changes its mind.
    await host.click('#invite-long');
    await seen(host, 'invite-text');
    await guest.fill('#join-text', await host.inputValue('#invite-text'));
    await guest.click('#join-go');
    await guest.waitForSelector('#join-leave', {timeout: 60000});
    await host.waitForFunction(() => /has joined/.test(
      document.getElementById('invite-progress').textContent), null, {timeout: 20000});
    check('the page forgets a used invitation', await host.inputValue('#invite-text') === '');
    await guest.click('#join-leave');
    await guest.click('#confirm-ok');
    await guest.waitForFunction(() => !!NET && !NET.adopted);
  },
};

(async () => {
  const browser = await chromium.launch(process.env.NMESH_CHROMIUM
    ? {executablePath: process.env.NMESH_CHROMIUM} : {});
  const errors = [];
  try{
    const pages = [];
    for(const url of [hostURL, guestURL]){
      const page = await (await browser.newContext({acceptDownloads: true})).newPage();
      page.setDefaultTimeout(20000);
      page.on('pageerror', (error) => errors.push(String(error)));
      await signIn(page, url);
      pages.push(page);
    }
    await SCENARIOS[scenario](...pages);
    check('no error on either page', !errors.length, errors);
  }catch(error){ fails++; console.log('FAIL', error.message, errors); }
  finally{ await browser.close(); }
  process.exit(fails ? 1 : 0);
})();

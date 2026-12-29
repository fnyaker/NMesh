// The chat page, driven the way a person drives it, on a real console. Run by
// test_chat_browser.py:
//   node chat_browser_test.js <scenario> <url> <password> <peer id> [folder for pictures]
const {chromium} = require(process.env.NMESH_PLAYWRIGHT || 'playwright');
const [scenario, url, password, peer, shots] = process.argv.slice(2);

let fails = 0;
function check(name, ok, detail){
  if(!ok) fails++;
  console.log(ok ? 'ok  ' : 'FAIL', name,
              ok || detail === undefined ? '' : JSON.stringify(detail));
}
const wait = (ms) => new Promise((done) => setTimeout(done, ms));
const row = (page) => page.locator(`#chat-list [data-conv="${peer}"]`);
const lastToast = (page) => page.locator('#toasts .toast .t').last().textContent();

async function open(page){
  await page.goto(url + 'chat');
  await page.fill('#password', password);
  await page.click('#login-form button[type=submit]');
  await page.waitForSelector('#app:not(.hidden)');
  await row(page).click();
  await page.waitForSelector('#log .ch-m');
}

const SCENARIOS = {
  // The other machine writes once a second for as long as this runs.
  async arriving(page){
    const pictures = [], reads = [];
    page.on('request', (r) => {
      if(r.url().includes('/api/chat/avatar')) pictures.push(r.url());
      if(r.url().includes('/api/chat/read')) reads.push(r.url());
    });
    await open(page);
    await wait(1500);
    pictures.length = reads.length = 0;
    const before = await page.locator('#log .ch-m').count();
    // One arrives every second; how many fit in four is the machine's business.
    const deadline = Date.now() + 20000;
    const count = () => page.locator('#log .ch-m').count();
    while((await count() < before + 3 || reads.length < 2) && Date.now() < deadline) await wait(100);
    check('messages arrived', await count() >= before + 3);
    check('the open conversation has no unread badge',
          await row(page).locator('.badge').count() === 0);
    check('it is said to be read', reads.length >= 2, reads.length);
    check('the picture is not fetched again', pictures.length === 0, pictures);

    // A tab nobody looks at asks seldom, reads nothing, and catches up at once.
    const hide = (hidden) => page.evaluate((value) => {
      Object.defineProperty(document, 'hidden', {configurable:true, get:() => value});
      document.dispatchEvent(new Event('visibilitychange'));
    }, hidden);
    let polls = 0;
    page.on('request', (r) => { if(r.url().includes('/api/chat/messages')) polls++; });
    await hide(true);
    await wait(300);
    polls = 0; reads.length = 0;
    await wait(4000);
    check('a hidden tab asks seldom', polls <= 1, polls);
    check('and reads nothing', reads.length === 0, reads.length);
    const held = await page.locator('#log .ch-m').count();
    await hide(false);
    await wait(700);
    check('coming back catches up at once',
          await page.locator('#log .ch-m').count() > held && polls >= 1);
  },

  async states(page){
    await open(page);
    const quiet = page.locator('#log .ch-quiet', {hasText: 'No answer yet'});
    check('nobody answered, said once', await quiet.count() === 1);
    check('both messages are shown waiting',
          await page.locator('#log .ch-meta', {hasText: 'Waiting'}).count() === 2);
    const sent = [];
    page.on('request', (r) => {
      if(r.url().includes('/api/chat/edit')) sent.push(JSON.parse(r.postData()).text);
    });
    await page.click('#log [data-again=""]');
    await page.waitForFunction(() => !document.querySelector('[data-again=""]'));
    check('sending again sends every one of them, in order',
          sent.join() === 'are you there,hello?', sent);
    check('a picture that is gone is not a broken picture',
          await page.locator('#log img.ch-media').count() === 1);
    check('and says so', await page.locator('#log', {hasText: 'No longer on this machine'}).count() === 1);
    check('a failed file offers to go again',
          await page.locator('#log [data-again]:not([data-again=""])').count() === 1);
    if(shots) for(const width of [1280, 390]){
      await page.setViewportSize({width, height:800});
      await wait(200);
      await page.screenshot({path:`${shots}/chat-${width}.png`});
    }
  },

  async refusals(page){
    await open(page);
    const refuse = (path) => page.route('**' + path, (route) => route.fulfill(
      {status:400, contentType:'application/json', body:'{"ok":false}'}));
    const mine = page.locator('#log .ch-m.mine', {hasText: 'got it'});
    const menu = async (action) => {
      await mine.locator('.ch-txt').click({button:'right'});
      await page.click(`#ctx [data-a="${action}"]`);
    };
    await refuse('/api/chat/edit');
    await menu('edit');
    await page.fill('#edit-text', 'something else');
    await page.click('#confirm-ok');
    await page.waitForSelector('#toasts .toast');
    check('edit', await lastToast(page) === 'That edit was not saved.');
    await refuse('/api/chat/delete');
    await menu('delete');
    check('deleting promises only what it can',
          (await page.textContent('#confirm-body')).includes('may keep it'));
    await page.click('#confirm-ok');
    await page.waitForFunction(() => document.querySelectorAll('#toasts .toast').length === 2);
    check('delete', await lastToast(page) === 'That message was not deleted.');
    await refuse('/api/chat/react');
    await menu('react');
    await page.click('#emoji-pop button');
    await page.waitForFunction(() => document.querySelectorAll('#toasts .toast').length === 3);
    check('react', await lastToast(page) === 'That reaction was not sent.');
    await refuse('/api/chat/profile');
    await page.click('#me-btn');
    await page.click('#save-prof');
    await page.waitForFunction(() => document.querySelectorAll('#toasts .toast').length === 4);
    check('profile', await lastToast(page) === 'Your photo and bio were not saved.');
    check('and the window stays open', await page.evaluate(() => $('settings').open));
    await page.evaluate(() => $('settings').close());
    await refuse('/api/chat/group');
    await page.click('#new-btn');
    await page.click('#nc-tab-grp');
    await page.fill('#grp-name', 'team');
    await page.click('#grp-members .ch-res');
    await page.click('#grp-create');
    await page.waitForFunction(() =>
      [...document.querySelectorAll('#toasts .t')].pop().textContent.includes('group'));
    check('group', await lastToast(page) === 'The group was not created.');
    check('and what was typed is still there',
          await page.evaluate(() => $('newchat').open && $('grp-name').value) === 'team');
    await page.evaluate(() => $('newchat').close());
    await page.fill('#msg', 'x'.repeat(16001));
    await page.click('#send-btn');
    check('a message too long is not cut in silence',
          (await lastToast(page)).includes('too long')
          && (await page.inputValue('#msg')).length === 16001);
  },

  async search(page){
    await open(page);
    // The first question is answered last.
    await page.route('**/api/chat/search', async (route) => {
      const {pseudo} = JSON.parse(route.request().postData());
      if(pseudo === 'broken') return route.fulfill({status:500, body:'{}'});
      await wait(pseudo === 'ann' ? 1500 : 50);
      await route.fulfill({contentType:'application/json', body:JSON.stringify(
        {results:[{id:(pseudo === 'ann' ? 'a' : 'b').repeat(40), pseudo:'found by ' + pseudo}]})});
    });
    for(const [box, list] of [['#nc-search', '#nc-results'], ['#side-search', '#side-results']]){
      if(box === '#nc-search') await page.click('#new-btn');
      await page.fill(box, 'ann');
      await wait(600);
      await page.fill(box, 'annabel');
      await wait(2000);
      const text = await page.textContent(list);
      check(box + ' shows the last question', text.includes('found by annabel'), text);
      check(box + ' and only that', !/found by ann(?!abel)/.test(text), text);
      await page.fill(box, 'broken');
      await wait(700);
      check(box + ' a search that failed is not "nobody"',
            (await page.textContent(list)).includes('The search did not work'));
      if(box === '#nc-search') await page.evaluate(() => $('newchat').close());
    }
  },
};

(async () => {
  const browser = await chromium.launch(
    process.env.NMESH_CHROMIUM ? {executablePath:process.env.NMESH_CHROMIUM} : {});
  const page = await (await browser.newContext(
    {locale:'en-US', viewport:{width:1280, height:800}})).newPage();
  page.setDefaultTimeout(15000);
  const errors = [];
  page.on('pageerror', (error) => errors.push(String(error)));
  try{ await SCENARIOS[scenario](page); }
  catch(error){ check(scenario + ' ran to the end', false, String(error)); }
  check('no script error', errors.length === 0, errors);
  await browser.close();
  process.exit(fails ? 1 : 0);
})();

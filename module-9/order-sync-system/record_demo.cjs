// Records the demonstration video (demo/demo.mp4): the shop on the left and the integration monitor on the right.
// Needs a freshly started system (python start.py --fresh), Node with playwright-core, a Chromium binary and ffmpeg.
// Run: CHROMIUM=/path/to/chromium node record_demo.cjs
// With SHOTS=1 it runs the same story without video at double resolution and saves the report screenshots in
// report/screens/ (start the system fresh again first). Screenshots are not taken while recording because they
// disturb the video frames.
// The browser runs headless with its own empty profile, so nothing appears on screen.
const { chromium } = require('playwright-core');
const { execFileSync } = require('child_process');
const fs = require('fs');
const path = require('path');

const BASE = 'http://127.0.0.1:5090';
const EXE = process.env.CHROMIUM || `${process.env.HOME}/Applications/Chromium.app/Contents/MacOS/Chromium`;
const OUT = path.join(__dirname, 'demo');
const SHOTS = path.join(__dirname, 'report', 'screens');
const LOAD = JSON.parse(fs.readFileSync(path.join(__dirname, 'output', 'load_test.json'), 'utf8'));
const [STEADY, BURST, FLAKY] = LOAD;
const SHOT_MODE = process.env.SHOTS === '1';

(async () => {
  fs.rmSync(path.join(OUT, 'raw'), { recursive: true, force: true });
  fs.mkdirSync(SHOTS, { recursive: true });
  const browser = await chromium.launch({ executablePath: EXE, headless: true });
  const ctx = await browser.newContext(SHOT_MODE ? { viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 2 } :
    { viewport: { width: 1920, height: 1080 }, recordVideo: { dir: path.join(OUT, 'raw'), size: { width: 1920, height: 1080 } } });
  const page = await ctx.newPage();
  const wait = ms => page.waitForTimeout(ms);
  const caption = t => page.evaluate(t => window.setCaption(t), t);
  const shot = async (sel, name) => SHOT_MODE &&
    page.screenshot({ path: path.join(SHOTS, name + '.png'), clip: await page.locator(sel).boundingBox() });
  await page.goto(`${BASE}/demo`);
  await page.waitForFunction(() => document.querySelectorAll('iframe').length === 2);
  await wait(1500);
  const shop = page.frames().find(f => f.url() === `${BASE}/`);
  const ops = page.frames().find(f => f.url().endsWith('/dashboard'));
  await shop.waitForFunction(() => window.demo && document.querySelectorAll('.prod').length === 6);
  await ops.waitForFunction(() => window.demo);
  const input = (f, id) => f.locator(`#${id} input, input#${id}`).first();
  const buy = async (adds, name, email) => {
    for (const id of adds) { await shop.click(`#add-${id}`); await wait(350); }
    await input(shop, 'f-name').fill('');
    await input(shop, 'f-name').type(name, { delay: 30 });
    await input(shop, 'f-email').fill('');
    await input(shop, 'f-email').type(email, { delay: 25 });
    await wait(400);
    await shop.click('#btn-checkout');
    await shop.waitForFunction(() => document.querySelector('iframe.pay'));
  };
  const payFrame = () => page.frames().find(f => f.url().includes('/checkout/'));
  const pay = async () => {
    let f; for (let i = 0; i < 50 && !(f = payFrame()); i++) await wait(100);
    await f.waitForSelector('#pay');
    await input(f, 'card').type('4242424242424242', { delay: 30 });
    await wait(500);
    await f.click('#pay');
  };

  await caption('An online shop takes card payments through a payment gateway. Every paid order is synced to email, ' +
                'a finance ledger and sales analytics through AWS cloud services.');
  await wait(6500);

  // OAuth sign-in on the dashboard
  await caption('The monitoring dashboard signs in with OAuth 2.0 client credentials and gets a short-lived access token.');
  await input(ops, 'f-secret').type('dashboard-demo-secret', { delay: 30 });
  await wait(600);
  await ops.click('#btn-signin');
  await wait(3500);

  // happy path
  await caption('A customer fills the cart and checks out. The shop opens a payment at the gateway with its secret API key.');
  await buy([1, 1, 3], 'Amina Otieno', 'amina@example.com');
  await wait(2500);
  await caption("The card is typed on the gateway's own page, so card details never reach the shop. Stripe test card 4242.");
  await shot('#shop', 'shop-checkout');
  await pay();
  await shop.waitForFunction(() => window.demo.vm.order && window.demo.vm.order.status === 'paid');
  await caption('The gateway sends a signed webhook. The shop checks the signature and publishes an OrderPaid event to SNS. ' +
                'Three SQS queues feed the email, ledger and analytics functions.');
  await wait(7000);
  await shot('#shop', 'shop-order');
  await shot('#ops', 'ops-first-order');
  await caption('The finance ledger is a DynamoDB table. The new order is already in it.');
  await ops.evaluate(() => window.demo.go('Ledger'));
  await wait(4500);
  await caption('The confirmation email went out through Amazon SES.');
  await ops.evaluate(() => window.demo.go('Inbox'));
  await wait(4500);
  await ops.evaluate(() => window.demo.go('Overview'));

  // outage, retries, dead letter, alert
  await caption('Now a fault test. The email service is switched off to simulate an outage.');
  await wait(1200);
  await ops.click('#t-email');
  await wait(3000);
  await shop.evaluate(() => window.demo.go('shop'));
  await caption('A second customer pays. The ledger and analytics sync at once. The email fails and is retried after 1, 2 and 4 seconds.');
  await buy([6], 'Brian Kiptoo', 'brian@example.com');
  await wait(1200);
  await pay();
  await shop.waitForFunction(() => window.demo.vm.order && window.demo.vm.order.status === 'paid');
  await shop.waitForFunction(() => { const s = window.demo.vm.order.sync.email; return s && s.status === 'dead'; },
                             null, { timeout: 30000 });
  await caption('After four failed attempts the message moves to the dead-letter queue. The monitor raises an alert ' +
                'and SNS emails the operations team.');
  await wait(3500);
  await shot('#ops', 'ops-dead-letter');
  await shot('#shop', 'shop-dead');
  await wait(3500);
  await caption('The service is restored. One click replays the dead letter and the customer gets exactly one email.');
  await ops.click('#t-email');
  await wait(2500);
  await ops.click('#btn-replay');
  await shop.waitForFunction(() => window.demo.vm.order.sync.email.status === 'done', null, { timeout: 20000 });
  await wait(5000);

  // a short burst so the counters move, with the load test results
  const burst = (async () => {     // sent from Node, like other customers on other devices
    const pays = [];
    for (let i = 0; i < 40; i++) {
      const r = await fetch(`${BASE}/api/orders`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: 'Load customer ' + i, email: `load${i}@example.com`,
                               items: [{ product_id: 1 + i % 6, qty: 1 }] }) });
      const o = await r.json();
      pays.push(fetch(o.checkout_url + '/pay', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                                 body: JSON.stringify({ card: '4242424242424242' }) }));
      await new Promise(r => setTimeout(r, 120));
    }
    await Promise.all(pays);
  })();
  await caption(`Load test. ${STEADY.orders} orders at ${STEADY.rate} a second synced with a median of ${STEADY.p50_ms} ms. ` +
                `A burst of ${BURST.orders} orders was cleared in ${BURST.settle_s} seconds.`);
  await burst;
  await wait(5000);
  await shot('#ops', 'ops-overview');
  await caption(`With ${Math.round(FLAKY.fail_rate * 100)} percent of email calls failing there were ${FLAKY.retries} retries. ` +
                'Every order still got one ledger row and exactly one email.');
  await wait(6500);
  await caption('The code, tests and load test are in the public repository (module-9). Thank you.');
  await wait(4000);

  if (SHOT_MODE) { await browser.close(); console.log('saved screenshots in', SHOTS); process.exit(0); }
  const video = await page.video().path();
  await ctx.close();
  await browser.close();          // our own headless browser, not a shared one
  const mp4 = path.join(OUT, 'demo.mp4');
  execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-i', video, '-c:v', 'libx264', '-pix_fmt', 'yuv420p',
                          '-crf', '27', '-preset', 'slow', '-movflags', '+faststart', mp4]);
  fs.rmSync(path.join(OUT, 'raw'), { recursive: true, force: true });
  console.log('saved', mp4);
  process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });

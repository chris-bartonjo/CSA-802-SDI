// Records the demonstration video (demo/demo.mp4): an organizer laptop and a student phone side by side.
// Needs a freshly seeded server (python seed.py; uvicorn server:app --port 5088), Node with playwright-core,
// a Chromium binary and ffmpeg. Run: CHROMIUM=/path/to/chromium node record_demo.cjs
// The browser runs headless with its own empty profile, so nothing appears on screen.
const { chromium } = require('playwright-core');
const { execFileSync } = require('child_process');
const fs = require('fs');
const path = require('path');

const BASE = 'http://127.0.0.1:5088';
const EXE = process.env.CHROMIUM || `${process.env.HOME}/Applications/Chromium.app/Contents/MacOS/Chromium`;
const OUT = path.join(__dirname, 'demo');
const LOAD = JSON.parse(fs.readFileSync(path.join(__dirname, 'output', 'load_test.json'), 'utf8'));
const BIG = LOAD.fanout[LOAD.fanout.length - 1];
const BRIAN = 4;

(async () => {
  // wait for the reminder job to create the "starting soon" alert so the phone opens with it
  for (let i = 0; i < 30; i++) {
    const n = await (await fetch(`${BASE}/api/notifications?user_id=3`)).json();
    if (n.items.some(x => x.title === 'Starting soon')) break;
    await new Promise(r => setTimeout(r, 1000));
  }
  fs.rmSync(path.join(OUT, 'raw'), { recursive: true, force: true });
  const browser = await chromium.launch({ executablePath: EXE, headless: true });
  const ctx = await browser.newContext({ viewport: { width: 1920, height: 1080 },
                                         recordVideo: { dir: path.join(OUT, 'raw'), size: { width: 1920, height: 1080 } } });
  const page = await ctx.newPage();
  const wait = ms => page.waitForTimeout(ms);
  const caption = t => page.evaluate(t => window.setCaption(t), t);
  await page.goto(`${BASE}/demo.html`);
  const frame = re => page.frames().find(f => re.test(f.url()));
  await page.waitForFunction(() => document.querySelectorAll('iframe').length === 2);
  await wait(1500);
  const desk = frame(/user=1/), phone = frame(/user=3/);
  for (const f of [desk, phone]) await f.waitForFunction(() => window.demo && document.querySelectorAll('.ev').length > 0);
  const api = (method, url, body) => desk.evaluate(([m, u, b]) => fetch(u, { method: m,
    headers: { 'Content-Type': 'application/json' }, body: b ? JSON.stringify(b) : undefined }).then(r => r.json()),
    [method, url, body]);
  const card = id => phone.locator(`#ev-${id}`);

  await caption('Real-time school event system. An organizer on a laptop and a student on a phone, both connected over WebSockets.');
  await wait(6000);
  await caption('The phone lists the events. The football final is live with a running clock. A reminder says the science fair starts soon.');
  await wait(6500);

  // live tracking
  await desk.evaluate(() => window.demo.go('live', 1));
  await phone.evaluate(() => window.demo.go('live', 1));
  await caption('Live tracking. The organizer records a goal. The score changes on the phone at once and followers get an alert.');
  await wait(2500);
  await desk.click('#btn-goal-away');
  await wait(4500);
  await caption('Commentary lines reach every screen as soon as they are posted.');
  await desk.locator('#comment-box input, input#comment-box').first().click();
  await desk.locator('#comment-box input, input#comment-box').first().type('Yellow card for Simba number 6.', { delay: 35 });
  await desk.click('#btn-post');
  await wait(4000);

  // RSVP with capacity and waitlist
  await desk.evaluate(() => window.demo.go('manage'));
  await phone.evaluate(() => window.demo.go('events'));
  await card(3).scrollIntoViewIfNeeded();
  await caption('RSVP. The career talk has 39 of its 40 seats taken. Amina takes the last seat.');
  await wait(3000);
  await card(3).locator('.q-btn-toggle button').first().click();
  await wait(3500);
  await caption('Brian taps Going on his own phone. The talk is full, so he joins the waitlist. Both screens update.');
  await api('POST', '/api/events/3/rsvp', { user_id: BRIAN, response: 'going' });
  await wait(4500);
  await caption('Amina gives up her seat. It passes to Brian automatically and he gets a notification.');
  await card(3).locator('.q-btn-toggle button').nth(2).click();
  await wait(4500);

  // organizer edit with a notification to followers
  await caption('The organizer moves the science fair to the library. Amina is going, so her phone gets an alert.');
  await phone.evaluate(() => window.scrollTo({ top: 0, behavior: 'smooth' }));
  await desk.click('#edit-2');
  await wait(1200);
  const venue = desk.locator('#f-venue input, input#f-venue').first();
  await venue.fill('');
  await venue.type('Library', { delay: 60 });
  await wait(600);
  await desk.click('#btn-save');
  await wait(5000);

  // offline and catch-up
  await phone.evaluate(() => { window.demo.offline(); window.demo.go('events'); });
  await desk.evaluate(() => window.demo.go('live', 1));
  await caption('The phone loses its connection. Its header now shows Offline.');
  await wait(3500);
  await caption('While it is offline the organizer records a goal for Simba and then half time.');
  await desk.click('#btn-goal-home');
  await wait(1800);
  await desk.click('#btn-half');
  await wait(3000);
  await caption('The phone reconnects with the number of the last update it saw. The server sends exactly the updates it missed.');
  await phone.evaluate(() => window.demo.online());
  await wait(6000);

  // calendar integration
  await phone.evaluate(() => window.demo.go('calendar'));
  await caption('Calendar view. Any event can be added to a calendar, and the iCalendar feed works in Google, Outlook and Apple calendars.');
  await wait(6500);
  await phone.evaluate(() => window.demo.go('alerts'));
  await caption('All alerts are kept, so a phone that was closed still sees them when it opens.');
  await wait(5000);

  const n = x => x.toLocaleString('en-US');
  await caption(`Load test. ${n(BIG.clients)} connected clients received all ${BIG.updates} live updates with none missed. ` +
                `95 percent arrived within ${Math.round(BIG.p95_ms)} ms on one laptop.`);
  await wait(6500);
  await caption('The code, tests and load test are in the public repository (module-8). Thank you.');
  await wait(4000);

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

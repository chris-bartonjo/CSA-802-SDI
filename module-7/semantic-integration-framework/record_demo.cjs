// Records the demonstration video of the query process (demo/demo.mp4).
// Needs: the app running (python app.py), Node with playwright-core, a Chromium binary and ffmpeg.
//   CHROMIUM=/path/to/chromium node record_demo.cjs
// The browser runs headless with its own empty profile, so nothing appears on screen.
const { chromium } = require('playwright-core');
const { execFileSync } = require('child_process');
const fs = require('fs');
const path = require('path');

const URL = 'http://127.0.0.1:5077';
const EXE = process.env.CHROMIUM || `${process.env.HOME}/Applications/Chromium.app/Contents/MacOS/Chromium`;
const OUT = path.join(__dirname, 'demo');
const SUMMARY = JSON.parse(fs.readFileSync(path.join(__dirname, 'output', 'summary.json'), 'utf8'));
const n = x => x.toLocaleString('en-US');
const MAPPED = SUMMARY.before_reasoning.triples;
const INFERRED = SUMMARY.after_reasoning.triples - MAPPED;

const LIVE_QUERY = `PREFIX cdo:  <http://example.org/cdo#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>

SELECT ?city ?population
WHERE {
  ?kenya cdo:iso3Code "KEN" .
  ?c cdo:locatedIn ?kenya ; rdfs:label ?city ; cdo:population ?population .
}
ORDER BY DESC(?population)`;

const SCENES = [
  ['01', 'Query 1. Every country gets one IRI from its ISO3 code, so the three sources meet. 209 countries are described by all three.'],
  ['02', 'Query 2. The sources name the same country differently. The mapping keeps every name as a label on one country.'],
  ['03', 'Query 3. Capitals in the World Bank XML are checked against the database. 16 differ only in accents, 8 are real differences.'],
  ['09', 'Query 9. The CSV says its area column is in square miles. Summed, the values only fit Earth\'s land area as km2.'],
  ['06', 'Query 6. One question that needs all three sources: an East African profile with 2024 figures, area and capitals.'],
  ['07', 'Query 7. CapitalCity is never stated in any source. The OWL reasoner infers it from hasCapital and its inverse.'],
];

(async () => {
  fs.rmSync(path.join(OUT, 'raw'), { recursive: true, force: true });
  const browser = await chromium.launch({ executablePath: EXE, headless: true });
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 720 },
                                         recordVideo: { dir: path.join(OUT, 'raw'), size: { width: 1280, height: 720 } } });
  const page = await ctx.newPage();
  const wait = ms => page.waitForTimeout(ms);
  const caption = t => page.evaluate(t => window.setCaption(t), t);
  const toTop = () => page.evaluate(() => window.scrollTo({ top: 0, behavior: 'smooth' }));
  const toTable = () => page.evaluate(() => {
    const t = document.querySelector('.q-table__container');
    if (t) t.scrollIntoView({ block: 'end', behavior: 'smooth' });
  });

  await page.goto(URL);
  await page.waitForFunction(() => window.setCaption && document.querySelectorAll('.query-item').length > 0);
  await caption('Semantic integration demo. A CSV file, a SQLite database and World Bank XML are mapped to one OWL ontology.');
  await wait(5000);
  await caption(`The integrated graph holds ${n(MAPPED)} triples mapped with RML and R2RML. OWL 2 RL reasoning added ${n(INFERRED)} more.`);
  await wait(5000);

  for (const [id, text] of SCENES) {
    await toTop();
    await page.click(`#q-${id}`);
    await caption(text);
    await wait(2500);
    await page.click('#run');
    await page.waitForSelector('.q-table__container');
    await wait(1500);
    await toTable();
    await wait(4500);
  }

  await toTop();
  await caption('A new question typed live. Which Kenyan cities have more than 250,000 people?');
  await page.evaluate(() => window.newQuery());
  const box = page.locator('.query-box textarea');
  await box.click();
  await box.type(LIVE_QUERY, { delay: 12 });
  await wait(800);
  await page.click('#run');
  await page.waitForSelector('.q-table__container');
  await wait(1200);
  await toTable();
  await wait(3500);
  await caption('The answer also shows a data error. Kagira and Kimunyu share one copied figure of 4.38 million people.');
  await wait(4500);
  await toTop();
  await page.click('#q-10');
  await caption('Query 10 looks for copied city populations in the database. It finds 25 groups, so these values are flagged.');
  await wait(2000);
  await page.click('#run');
  await page.waitForSelector('.q-table__container');
  await wait(1200);
  await toTable();
  await wait(5000);
  await toTop();
  await caption('Ontology, mappings, pipeline and queries are in the public repository (module-7). Thank you.');
  await wait(4000);

  const video = await page.video().path();
  await ctx.close();
  await browser.close();          // our own headless browser, not a shared one
  const mp4 = path.join(OUT, 'demo.mp4');
  execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-i', video, '-c:v', 'libx264', '-pix_fmt', 'yuv420p',
                          '-crf', '26', '-preset', 'slow', '-movflags', '+faststart', mp4]);
  fs.rmSync(path.join(OUT, 'raw'), { recursive: true, force: true });
  console.log('saved', mp4);
  process.exit(0);
})();

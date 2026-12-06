// Real browsers for the goal search: search engines serve scripted HTTP clients decoy or block pages (Bing answered
// "Nathan" with French textbook sites, DuckDuckGo its anomaly page, Google a captcha), while headless Chrome gets the
// results a person gets. One long-lived Chrome, PAGES tabs, each tab works one query at a time; goal_plans.py talks to
// this over stdin/stdout, one JSON object per line: {id, engine, q} -> {id, results:[{url,title,snippet,date}]} or
// {id, blocked:true}. Engines: bing, ddg, brave. playwright-core comes from .context/browser-test (NODE_PATH).
const { chromium } = require('playwright-core');
const readline = require('readline');

const PAGES = Number(process.env.SEARCH_PAGES || 4);
const dec = h => { try { const u = new URL(h); const a = u.searchParams.get('u'); if (a && a.startsWith('a1')) return Buffer.from(a.slice(2).replace(/-/g, '+').replace(/_/g, '/'), 'base64').toString('utf8'); } catch {} return h; };

const ENGINES = {
  bing: {
    url: q => 'https://www.bing.com/search?q=' + encodeURIComponent(q) + '&setlang=en',
    blocked: async p => false,
    read: p => p.$$eval('li.b_algo', els => els.slice(0, 8).map(e => ({
      url: e.querySelector('h2 a')?.href, title: e.querySelector('h2')?.innerText || '',
      snippet: (e.querySelector('.b_caption p') || e.querySelector('p'))?.innerText || '' }))).then(r => r.map(x => ({ ...x, url: dec(x.url) }))),
  },
  ddg: {
    url: q => 'https://html.duckduckgo.com/html/?q=' + encodeURIComponent(q.replace(/"/g, '')),
    blocked: async p => (await p.content()).includes('anomaly'),
    read: p => p.$$eval('div.result', els => els.slice(0, 8).map(e => ({
      url: e.querySelector('a.result__a')?.href, title: e.querySelector('a.result__a')?.innerText || '',
      snippet: e.querySelector('.result__snippet')?.innerText || '' }))).then(r => r.map(x => { try { const u = new URL(x.url); return { ...x, url: u.searchParams.get('uddg') || x.url }; } catch { return x; } })),
  },
  brave: {
    url: q => 'https://search.brave.com/search?q=' + encodeURIComponent(q) + '&source=web',
    blocked: async p => { const t = await p.title(); return /verify|captcha|rate limit/i.test(t) || (await p.content()).includes('Too Many Requests'); },
    read: p => p.$$eval('[data-type="web"], .snippet', els => els.slice(0, 8).map(e => {
      const a = e.querySelector('a[href^="http"]'); const d = e.querySelector('.generic-snippet, .snippet-description')?.innerText || '';
      const m = d.match(/^([A-Z][a-z]+ \d{1,2}, \d{4}) -\s*/);
      return { url: a?.href, title: e.querySelector('.title')?.innerText || a?.innerText || '', snippet: m ? d.slice(m[0].length) : d, date: m ? m[1] : null };
    })).then(r => r.filter(x => x.url && !x.url.includes('brave.com'))),
  },
};

(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const ctx = await browser.newContext({ locale: 'en-US', userAgent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36' });
  const free = []; for (let i = 0; i < PAGES; i++) free.push(await ctx.newPage());
  const waiting = [];
  const take = () => free.length ? Promise.resolve(free.pop()) : new Promise(r => waiting.push(r));
  const give = p => { const w = waiting.shift(); w ? w(p) : free.push(p); };
  const out = o => process.stdout.write(JSON.stringify(o) + '\n');
  const rl = readline.createInterface({ input: process.stdin });
  rl.on('line', async line => {
    let msg; try { msg = JSON.parse(line); } catch { return; }
    const eng = ENGINES[msg.engine]; if (!eng) return out({ id: msg.id, results: [] });
    const page = await take();
    try {
      await page.goto(eng.url(msg.q), { waitUntil: 'domcontentloaded', timeout: 20000 });
      if (msg.engine === 'brave') await page.waitForTimeout(600);   // results hydrate after load
      if (await eng.blocked(page)) return out({ id: msg.id, blocked: true });
      out({ id: msg.id, results: await eng.read(page) });
    } catch (e) { out({ id: msg.id, results: [], error: String(e.message).slice(0, 120) }); }
    finally { give(page); }
  });
  rl.on('close', async () => { await browser.close(); process.exit(0); });
  out({ ready: true, pages: PAGES });
})().catch(e => { process.stderr.write(e.message + '\n'); process.exit(1); });

// 用真的瀏覽器（runner 上的 Google Chrome）把網站走一遍，順便量版面、留截圖。
// 不用任何套件：直接用 DevTools 協定控制瀏覽器，走管線，不開埠。後端是 serve.py。
import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { crc32, deflateSync } from 'node:zlib';
import { odd } from './han.mjs';
import { ADMIN, close, KEY, LIVE, logs, OUT, PASS, PHOTO, photoArrived, serve, sleep, stage } from './stage.mjs';

const ready = serve();

// ── 瀏覽器 ──

const chrome = spawn('google-chrome', ['--headless=new', '--no-sandbox', '--remote-debugging-pipe', `--user-data-dir=${mkdtempSync(join(tmpdir(), 'chrome-'))}`, '--ignore-certificate-errors', '--no-first-run',
  '--disable-background-networking', '--lang=zh-TW', '--use-angle=swiftshader', '--enable-unsafe-swiftshader',
  '--host-resolver-rules=MAP live.irl.test 127.0.0.1:8443, MAP irl-admin.irl.test 127.0.0.1:8444, MAP * ~NOTFOUND, EXCLUDE 127.0.0.1', 'about:blank'], { stdio: ['ignore', 'ignore', 'ignore', 'pipe', 'pipe'] });
const waiting = new Map(), tabs = new Map();
let id = 0, rest = '';
chrome.stdio[4].setEncoding('utf8').on('data', x => {
  const parts = (rest + x).split('\0');
  rest = parts.pop();
  for (const p of parts) {
    const m = JSON.parse(p), w = waiting.get(m.id);
    if (w) { waiting.delete(m.id); clearTimeout(w[3]); if (m.error) w[1](new Error(`${w[2]}：${m.error.message}`)); else w[0](m.result); }
    else if (m.sessionId && tabs.has(m.sessionId)) tabs.get(m.sessionId).heard(m.method, m.params);
  }
});
const cdp = (method, params = {}, sessionId) => new Promise((ok, no) => {
  const n = ++id;                                    // 排在後面的分頁不會畫畫面，在那裡等重畫會永遠等不到，所以要有時間上限
  waiting.set(n, [ok, no, method, setTimeout(() => { waiting.delete(n); no(new Error(`${method}：60 秒沒有回應`)); }, 60_000)]);
  chrome.stdio[3].write(`${JSON.stringify({ id, method, params, sessionId })}\0`);
});

/** 不換行的空格（text.js 的 tie）只影響折行，找字和比對的時候當成一般的空格。 */
const PLAIN = ".replaceAll('\\u00a0', ' ')";
/** 在頁面裡找一個看得到的東西。有對話框開著時，只在對話框裡找。 */
const FIND = `(kind, text) => {
  const root = document.querySelector('dialog[open]') || document, seen = e => e.checkVisibility() && e.getBoundingClientRect().width;
  const all = [...root.querySelectorAll(kind)].filter(seen), say = e => e.textContent.trim()${PLAIN};
  return all.find(e => say(e) === text) || all.find(e => say(e).startsWith(text)) || null;
}`;

class Tab {
  /** bars：要不要看得到捲軸。手機的捲軸不占位置，所以平常藏起來；電腦的會占掉右邊一條。 */
  static async open({ width = 390, height = 844, dark = false, inject = '', cookie = '', context, bars = false } = {}) {
    const t = new Tab();
    t.context = context || (await cdp('Target.createBrowserContext')).browserContextId;
    t.target = (await cdp('Target.createTarget', { url: 'about:blank', browserContextId: t.context })).targetId;
    t.session = (await cdp('Target.attachToTarget', { targetId: t.target, flatten: true })).sessionId;
    Object.assign(t, { problems: [], replies: [] });
    tabs.set(t.session, t);
    for (const d of ['Page', 'Runtime', 'Network', 'Log']) await t.send(`${d}.enable`);
    await t.send('Emulation.setScrollbarsHidden', { hidden: !bars });
    await t.size(width, height);
    await t.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-color-scheme', value: dark ? 'dark' : 'light' }] });
    if (inject) await t.send('Page.addScriptToEvaluateOnNewDocument', { source: inject });
    if (cookie) await t.send('Network.setCookie', { name: '__Host-sid', value: cookie, url: `${LIVE}/`, path: '/', secure: true, httpOnly: true, sameSite: 'Lax' });
    return t;
  }

  send(method, params) { return cdp(method, params, this.session); }
  size(width, height) { return this.send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: false }); }

  /** 記下錯誤（包括被 CSP 擋下的）和每一個請求的結果。 */
  heard(method, p) {
    if (method === 'Runtime.exceptionThrown') this.problems.push(p.exceptionDetails.exception?.description || p.exceptionDetails.text);
    if (method === 'Runtime.consoleAPICalled' && ['error', 'assert'].includes(p.type)) this.problems.push(p.args.map(a => a.value ?? a.description).join(' '));
    if (method === 'Log.entryAdded' && p.entry.level === 'error' && p.entry.source !== 'network') this.problems.push(p.entry.text);
    if (method === 'Network.responseReceived') this.replies.push([p.response.status, p.response.url]);
    if (method === 'Page.fileChooserOpened') this.chosen(p.backendNodeId);
    if (method === 'Fetch.requestPaused') this.met(p.requestId)?.catch(() => {});
  }

  /** 符合這個樣式的請求先扣著，由 does 決定怎麼回。when 是 Response 的話，等中繼站回答了才扣。 */
  async meet(pattern, does, when = 'Request') {
    this.met = does;
    await this.send('Fetch.enable', { patterns: [{ urlPattern: pattern, requestStage: when }] });
  }
  give(requestId, responseCode, headers, body = '') { return this.send('Fetch.fulfillRequest', { requestId, responseCode, responseHeaders: Object.entries(headers).map(([name, value]) => ({ name, value })), body: Buffer.from(body).toString('base64') }); }

  /** 這個網址開頭的程式，換成我們給的。 */
  replace(start, code) { return this.meet(`${start}*`, id => this.give(id, 200, { 'Content-Type': 'text/javascript' }, code)); }

  async run(code, ...args) {
    const expression = `(async () => { const v = await (${code})(...${JSON.stringify(args)}); return v instanceof Node ? true : v; })()`;
    const r = await this.send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true, userGesture: true });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
    const v = r.result.value;
    return v === undefined ? v : JSON.parse(JSON.stringify(v).replaceAll('\u00a0', ' '));
  }

  async until(what, code, args = [], ms = 15_000) {
    for (const end = Date.now() + ms; ; await sleep(100)) {
      const v = await this.run(code, ...args).catch(e => { if (Date.now() > end) throw e; });        // 正在換頁時會失敗，再試
      if (v) return v;
      if (Date.now() > end) throw new Error(`等不到：${what}\n畫面上是：${(await this.text()).slice(0, 700)}`);
    }
  }

  text() { return this.run('() => document.body.innerText'); }
  see(words, ms) { return this.until(words, `w => document.body.innerText${PLAIN}.includes(w)`, [words], ms); }
  gone(words, ms) { return this.until(`「${words}」消失`, `w => !document.body.innerText${PLAIN}.includes(w)`, [words], ms); }
  goto(url) { return this.send('Page.navigate', { url }); }

  /** 真的用滑鼠按：先捲到看得到的地方，再確認那個位置沒有被別的東西蓋住。那一瞬間剛好重畫、或上面的東西展開把它推走了，就再找一次。 */
  async press(what, code, args) {
    let at = { again: true };
    for (let i = 0; at.again && i < 5; i++) {
      await this.until(what, code, args);
      at = await this.run(`async (...a) => {
        const e = (${code})(...a);
        e?.scrollIntoView({ block: 'center' });
        await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
        if (!e?.isConnected) return { again: true, over: '（一直重畫）' };
        const b = e.getBoundingClientRect(), x = b.left + b.width / 2, y = b.top + b.height / 2, top = document.elementFromPoint(x, y);
        return { x, y, off: e.disabled, again: !top, over: !top ? '畫面外' : e.contains(top) || top.contains(e) ? '' : top.outerHTML.slice(0, 160) };
      }`, ...args);
    }
    assert.ok(!at.over, `「${what}」按不到，上面是 ${at.over}`);
    assert.ok(!at.off, `「${what}」不能按`);
    for (const type of ['mousePressed', 'mouseReleased']) await this.send('Input.dispatchMouseEvent', { type, x: at.x, y: at.y, button: 'left', clickCount: 1 });
  }

  click(text, kind = 'button,a,summary') { return this.press(text, FIND, [kind, text]); }
  tab(name) { return this.press(name, "(k, t) => [...document.querySelectorAll('#tabs button')].find(b => b.textContent === t)", ['', name]); }

  /** 按下去會請人選檔案的按鈕：直接給它這個檔案。 */
  async pick(text, file) {
    await this.send('Page.setInterceptFileChooserDialog', { enabled: true });
    const box = new Promise(ok => { this.chosen = ok; });
    await this.click(text);
    await this.send('DOM.setFileInputFiles', { files: [file], backendNodeId: await box });
  }

  /** 某個標題底下的東西，例如某項功能的開關。 */
  inside(title, kind) { return this.press(`${title} 的 ${kind}`, `(t, k) => { const h = [...document.querySelectorAll('strong,h2,h3')].find(e => e.textContent.trim() === t); return h && ['li', '.part', '.hd', 'section'].map(x => h.closest(x)).find(Boolean).querySelector(k); }`, [title, kind]); }

  /** 打開一項功能，等清單重畫完：打開後會多出設定，下面的會往下移，太快按下一個會按錯地方。 */
  async turnOn(title) {
    await this.inside(title, 'input.sw');
    await this.until(`${title}打開了`, `t => [...document.querySelectorAll('.feat li')].some(li => li.querySelector('strong').textContent.trim() === t && li.querySelector('input.sw').checked && li.querySelector('details'))`, [title]);
  }

  async fill(label, value) {
    const input = `t => { const l = (${FIND})('label', t) || (e => e && e.closest('.part,section'))((${FIND})('h2', t)); return l && l.querySelector('input,select,textarea'); }`;
    await this.press(label, input, [label]);
    await this.run(`t => { const i = (${input})(t); i.focus(); i.select && i.select(); }`, label);
    if (value) return this.send('Input.insertText', { text: value });
    for (const type of ['keyDown', 'keyUp']) await this.send('Input.dispatchKeyEvent', { type, key: 'Backspace', code: 'Backspace', windowsVirtualKeyCode: 8 });      // 清空
  }

  async choose(label, value) {
    await this.until(label, `t => Boolean((${FIND})('label', t))`, [label]);
    await this.run(`(t, v) => { const s = (${FIND})('label', t).querySelector('select'); s.value = v; s.dispatchEvent(new Event('change', { bubbles: true })); }`, label, value);
  }

  async shot(name, box) {
    const { cssContentSize: all } = await this.send('Page.getLayoutMetrics');
    const clip = box ? { ...box, scale: 3 } : { x: 0, y: 0, width: all.width, height: Math.min(all.height, 6000), scale: 1 };
    const { data } = await this.send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true, clip }), file = join(OUT, `${name}.png`);
    writeFileSync(file, Buffer.from(data, 'base64'));
    return file;
  }

  async close() {
    tabs.delete(this.session);
    await cdp('Target.closeTarget', { targetId: this.target });
  }

  /** 到這裡為止沒有任何錯誤，也沒有連到別的地方。also：這一項測試另外准許的地方。 */
  clean(...also) {
    assert.deepEqual(this.problems, []);
    assert.deepEqual(this.replies.filter(([, url]) => ![LIVE, ADMIN, ...also].some(x => url.startsWith(`${x}/`)) && !/^(data|blob|about):/.test(url)), []);
  }
}

// ── 量版面 ──

/** 回傳這一頁的毛病：橫向超出、按鈕太小、字被切掉、對比不夠。 */
const AUDIT = `() => {
  document.getAnimations().forEach(a => a instanceof CSSTransition && a.finish());       // 看板正在換顏色的話，量換好之後的
  const out = [], name = e => (e.tagName.toLowerCase() + (e.className ? '.' + [...e.classList].join('.') : '') + '「' + (e.textContent || e.value || '').trim().slice(0, 18) + '」');
  const doc = document.documentElement, root = document.querySelector('dialog[open]') || document.body;
  if (doc.scrollWidth > doc.clientWidth) out.push('整頁橫向超出 ' + (doc.scrollWidth - doc.clientWidth) + ' px');
  const parse = c => { const n = c.match(/[\\d.]+/g).map(Number); return c.startsWith('color(srgb') ? [n[0] * 255, n[1] * 255, n[2] * 255, n[3] ?? 1] : [n[0], n[1], n[2], n[3] ?? 1]; };
  const over = (a, b) => [0, 1, 2].map(i => a[i] * a[3] + b[i] * (1 - a[3])).concat(1);
  const back = e => { const chain = []; for (let p = e; p; p = p.parentElement) chain.unshift(parse(getComputedStyle(p).backgroundColor)); return chain.reduce((b, a) => over(a, b), [255, 255, 255, 1]); };
  const lum = c => { const [r, g, b] = c.map(v => { v /= 255; return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; }); return .2126 * r + .7152 * g + .0722 * b; };
  for (const e of root.querySelectorAll('*')) {
    const r = e.getBoundingClientRect();
    if (!r.width || !r.height || !e.checkVisibility({ visibilityProperty: true, opacityProperty: true })) continue;
    if (e.closest('svg') || e.matches('.offpage')) continue;
    if (r.right > doc.clientWidth + 1 && !e.closest('.chat,.prev,.leg,.route')) out.push(name(e) + ' 超出右邊 ' + Math.round(r.right - doc.clientWidth) + ' px');
    const need = e.matches('.btn:not(.small)') ? 56 : e.matches('.tools .btn') && innerWidth >= 760 ? 36 : e.matches('.btn,.quiet,.tabs button,input:not([type=radio]):not([type=checkbox]),select') ? 44 : e.matches('summary') ? 40 : e.matches('.pick label,.tick') ? (e.closest('.pickers') && innerWidth >= 960 ? 38 : 44) : 0;
    if (r.height < need - .5) out.push(name(e) + ' 只有 ' + Math.round(r.height) + ' px 高');
    if (e.matches('.btn,.tabs button,.route b,.route .n,.sign h2,.pick b,.pick small') && e.scrollWidth > e.clientWidth + 1) out.push(name(e) + ' 的字放不下');
    for (const n of e.childNodes) if (n.nodeType === 3 && !e.closest('.chat')) for (const m of n.data.matchAll(/[，。、？！；：）」”]/g)) {
      const g = document.createRange(), at = i => { g.setStart(n, i); g.setEnd(n, i + 1); return g.getBoundingClientRect(); }, was = m.index && at(m.index - 1), now = was && at(m.index);
      if (was.height && now.height && now.top > was.top + was.height / 2) out.push(name(e) + ' 的標點跑到行首：' + n.data.slice(Math.max(0, m.index - 8), m.index + 4));
    }
    if (e.matches('.pick b')) for (const m of e.textContent.matchAll(/[A-Za-z]{2,}/g)) { const g = document.createRange(); g.setStart(e.firstChild, m.index); g.setEnd(e.firstChild, m.index + m[0].length); if (new Set([...g.getClientRects()].map(x => Math.round(x.top))).size > 1) out.push(name(e) + ' 的英文字從中間斷開'); }
    if (e.matches('.tiles,.seg') && (e.matches('.tiles') || e.children.length === 2)) { const w = [...e.children].map(x => x.getBoundingClientRect().width); if (Math.max(...w) - Math.min(...w) > 1) out.push(name(e) + ' 的格子不一樣寬'); }
    const own = [...e.childNodes].some(n => n.nodeType === 3 && n.data.trim());
    if (own && !e.closest(':disabled,.prev,.leg')) {
      const s = getComputedStyle(e), bg = back(e), fg = over(parse(s.color), bg), [a, b] = [lum(fg), lum(bg)].sort((x, y) => y - x), ratio = (a + .05) / (b + .05), big = parseFloat(s.fontSize) >= 24 || (parseFloat(s.fontSize) >= 18.6 && s.fontWeight >= 700);
      if (ratio < (big ? 3 : 4.5)) out.push(name(e) + ' 對比只有 ' + ratio.toFixed(1));
    }
  }
  return [...new Set(out)].slice(0, 12);
}`;

/** 懶人包最上面那一行：現在選了哪些。 */
const chosen = t => t.run("() => [...document.querySelectorAll('.sum b')].map(b => b.textContent).join(' · ')");
/** 捲到最下面的選項時，那一行還看得到：真的有捲動、沒有被別的東西蓋住、在頁籤下面、也沒有壓到那一題。 */
const kept = (t, last) => t.run(`last => {
  const e = [...document.querySelectorAll('.pickers legend')].find(x => x.textContent === last).parentElement, sum = document.querySelector('.sum'), first = document.querySelector('.pickers fieldset');
  e.scrollIntoView({ block: 'end' });
  const r = sum.getBoundingClientRect(), tabs = document.querySelector('#tabs').getBoundingClientRect(), at = [r.top + 2, r.bottom - 2].map(y => document.elementFromPoint(r.left + r.width / 2, y));
  return { moved: first.getBoundingClientRect().top < r.bottom, clear: at.every(n => n && sum.contains(n)), below: r.top >= tabs.bottom - 2, free: r.bottom <= e.getBoundingClientRect().top + 1 };
}`, last), KEPT = { moved: true, clear: true, below: true, free: true };

async function audit(t, name, widths = [250, 320, 390, 768, 1280]) {
  const bad = [];
  for (const w of widths) {
    await t.size(w, 800);
    await sleep(150);                                // 讓圖重畫
    for (const x of await t.run(AUDIT)) bad.push(`${name}（寬 ${w}）${x}`);
  }
  return bad;
}

// ── 假的 OBS 和 Moblin ──

const OBS = `(() => {
  const o = window.fake = { level: 5, scene: '開場', streaming: false, scenes: ['開場', '實況', '低碼率', '馬上回來', '暫離', '收播'], did: [] }, tell = (name, detail) => setTimeout(() => dispatchEvent(new CustomEvent(name, { detail })), 5);
  window.obsstudio = { getControlLevel: f => f(o.level), getStatus: f => o.busy || f({ streaming: o.streaming }), getCurrentScene: f => f({ name: o.scene, width: 1920, height: 1080 }), getScenes: f => f(o.scenes),
    setCurrentScene(name) { o.did.push(name); o.scene = name; tell('obsSceneChanged', { name }); },
    startStreaming() { o.did.push('start'); if (o.deaf) return; tell('obsStreamingStarting'); if (!o.slow) o.go(); },
    stopStreaming() { o.did.push('stop'); tell('obsStreamingStopping'); o.streaming = false; tell('obsStreamingStopped'); } };
  o.go = () => { o.streaming = true; tell('obsStreamingStarted'); };             // 連上了
  o.quit = () => { o.streaming = false; if (!o.late) tell('obsStreamingStopped'); };       // 自己出錯停下來：不會先說「正在停止」
})()`;
const MOBLIN = 'window.moblin = { subscribe(x) { this.asked = x; } }';
/** 假的 Cloudflare 驗證，照它的文件做。window.slow：一直在驗證，等人叫它通過。 */
const CLOUDFLARE = 'https://challenges.cloudflare.com', TURNSTILE = `(() => {
  const it = window.check = { n: 0, removed: 0, pass() { it.asked.callback('good ' + it.asked.action + ' ' + ++it.n); } }, start = () => window.slow || setTimeout(it.pass, 200);
  window.turnstile = { reset: start, remove() { it.removed++; }, render(box, o) {
    const w = document.createElement('p'), small = o.size === 'compact';
    Object.assign(w, { textContent: '驗證' });
    Object.assign(w.style, { width: small ? '150px' : '100%', minWidth: small ? '' : '300px', height: small ? '140px' : '65px', background: '#888', color: '#000' });
    box.append(w);
    it.asked = o;
    start();
    return 'w1';
  } };
})()`;

// ── 走一遍 ──

let bad = 0;
async function test(name, fn) {
  const t0 = Date.now(), open = new Set(tabs.values());
  try {
    await fn();
    console.log(`  ok    ${name}（${((Date.now() - t0) / 1000).toFixed(1)} 秒）`);
  } catch (e) {
    bad++;
    console.log(`  FAIL  ${name}\n${String(e.stack || e).split('\n').slice(0, 30).map(l => `          ${l}`).join('\n')}`);
    let i = 0;
    for (const t of tabs.values()) if (!open.has(t)) await t.shot(`FAIL-${name.slice(0, 12)}-${i++}`).catch(() => {});
  }
  for (const t of [...tabs.values()]) if (!open.has(t)) await t.close().catch(() => {});
}

/** 做一張 PNG。at(x, y) 是那一點的 [紅, 綠, 藍]。 */
function png(w, h, at) {
  const u32 = n => { const b = Buffer.alloc(4); b.writeUInt32BE(n); return b; };
  const part = (kind, data) => [u32(data.length), Buffer.from(kind), data, u32(crc32(Buffer.concat([Buffer.from(kind), data])))];
  const rows = Buffer.from(Array.from({ length: h }, (_, y) => [0, ...Array.from({ length: w }, (_, x) => at(x, y)).flat()]).flat());
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), part('IHDR', Buffer.concat([u32(w), u32(h), Buffer.from([8, 2, 0, 0, 0])])), part('IDAT', deflateSync(rows)), part('IEND', Buffer.alloc(0))].flat());
}

/** 記下每一格畫面：內容換過幾次、有幾個字、頁籤在哪裡、捲到哪裡。 */
const FRAMES = `(() => {
  window.seen = [];
  let n = 0, was = null;
  const tick = () => {
    const page = document.getElementById('page'), root = page && page.firstElementChild, tab = document.querySelector('#tabs button');
    if (root && root !== was) { was = root; n++; }
    if (page) seen.push({ n, words: page.innerText.trim().length, left: tab && tab.checkVisibility() ? Math.round(tab.getBoundingClientRect().left * 10) / 10 : -1, top: Math.round(scrollY) });
    requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
})()`;
const remember = lang => `try { localStorage.setItem('lang', '${lang}'); } catch {}`;
const scan = file => execFileSync('zbarimg', ['--raw', '-q', '-Sdisable', '-Sqrcode.enable', file], { encoding: 'utf8' }).trim();
/** 東西在整頁的哪個位置。會等它出現：QR code 是「展開」之後才畫的，機器慢的時候會晚一點。先捲到中間，不然可能被固定在上面的標題列蓋住。 */
const box = (t, css) => t.until(css, 'c => { const e = document.querySelector(c); e?.scrollIntoView({ block: "center", behavior: "instant" }); const r = e?.getBoundingClientRect(); return r?.width ? { x: r.x + scrollX, y: r.y + scrollY, width: r.width, height: r.height } : null; }', [css]);
const link = (t, start) => t.until(`${start} 的連結`, 's => (document.querySelector(`a[href^="${s}"]`) || {}).href', [start]);
const given = (t, i = 0) => t.until('可以複製的內容', 'i => (document.querySelectorAll(".copyable code")[i] || {}).textContent', [i]);
const fake = (t, code) => t.run(`() => (${code})(window.fake)`);
/** 「直播」頁最上面的狀態。時間軸上也有一樣的字，所以不能只看頁面上有沒有。 */
const sign = (t, words) => t.until(`狀態是「${words}」`, 'w => document.querySelector(".sign h2")?.textContent === w', [words], 20_000);
const speak = (t, text) => t.run('text => moblin.onmessage({ speechToText: { position: 0, text } })', text);
/** 浮層上疊在一起的東西。 */
const crossed = (t, css = '.chip:not([hidden]):not(.off)') => t.run(`css => {
  const all = [...document.querySelectorAll(css)].map(e => [e.textContent || e.className, e.getBoundingClientRect()]);
  return all.flatMap(([a, r], i) => all.slice(i + 1).filter(([, s]) => r.left < s.right && s.left < r.right && r.top < s.bottom && s.top < r.bottom).map(([b]) => a + '＋' + b));
}`, css);
/** 有沒有折行，縮到多小。 */
const fitted = t => t.run("() => [document.body.hasAttribute('data-fold'), Number(document.body.style.getPropertyValue('--fit'))]");
/** 被切掉一部分，或超出畫面的。 */
const cut = (t, css) => t.run(`css => [...document.querySelectorAll(css)].filter(e => {
  const r = e.getBoundingClientRect(), all = (e.closest('.prev') || document.body).getBoundingClientRect(), text = document.createRange();
  text.selectNodeContents(e);                                          // scrollWidth 會進位，差不到 1 像素的看不出來
  return r.width && ((!e.classList.contains('map') && text.getBoundingClientRect().right > r.right - parseFloat(getComputedStyle(e).paddingRight) + 1) || r.left < all.left - 1 || r.right > all.right + 1 || r.top < all.top - 1 || r.bottom > all.bottom + 1);
}).map(e => e.textContent || e.className)`, css);

await ready;

await test('新使用者：邀請、設定手機、試播、開播、暫離、下播、重新登入', async () => {
  const t = await Tab.open(), invite = await stage('invite', { nick: '小明' });
  await t.goto(invite.link);
  await t.see('小明，歡迎');
  await t.fill('帳號', 'xiaoming');
  await t.fill('密碼', '太短了');
  await t.click('建立帳號');
  assert.equal(await t.run('() => location.pathname'), '/i');         // 沒勾、密碼太短：瀏覽器自己就會擋
  await t.press('我已閱讀', "() => document.querySelector('.tick input[required]')", []);
  await t.fill('密碼', PASS);
  await t.click('建立帳號');
  await t.see('選好你要用的設備');
  assert.equal(await t.run('() => location.pathname + location.hash'), '/#help');
  const { who } = await stage('find', { nick: '小明' });

  await t.fill('串流金鑰', KEY);
  await t.click('儲存');
  await t.see(`末四碼是 ${KEY.slice(-4)}`);
  assert.ok(!(await t.run('() => document.documentElement.outerHTML')).includes(KEY));
  await t.click('產生手機設定');
  const moblin = await link(t, 'moblin://?'), setup = JSON.parse(decodeURIComponent(moblin.slice('moblin://?'.length)));
  assert.deepEqual([setup.streams.length, setup.streams[0].srt.latency, setup.streams[0].video.codec], [1, 3000, 'H.264/AVC']);
  await t.until('QR code', "() => Boolean(document.querySelector('svg.qr'))");
  await t.gone('金鑰已儲存');                                          // 提示會蓋在上面
  assert.equal(scan(await t.shot('qr', await box(t, 'svg.qr'))), moblin);
  const keep = () => t.press('保留自己的設定', "() => [...document.querySelectorAll('.steps .tick input')].find(i => i.parentElement.textContent.startsWith('Moblin'))", []);
  await keep();
  await t.see('只會加上「我的直播」');
  const kept = JSON.parse(decodeURIComponent((await link(t, 'moblin://?')).slice('moblin://?'.length)));
  assert.deepEqual([Object.keys(kept), 'selected' in kept.streams[0], kept.streams[0].url], [['streams'], false, setup.streams[0].url]);
  await t.see(`輸入 ${new URL(LIVE).host}`);                             // 首頁沒有換，要說怎麼在 Moblin 裡打開這個網站
  await keep();
  await t.see('匯入後會切換到「我的直播」');
  assert.equal(await link(t, 'moblin://?'), moblin);
  const own = await t.run("() => [...document.querySelectorAll('.copyable code')].map(c => c.textContent)");
  assert.deepEqual(own, ['{city} {conditions} {temperature}\n{speed}  {distance}\n{subtitles}']);          // 不經過中繼站的走法

  await t.click('開始試播');
  await t.see('等待手機連線');
  await stage('refuse', { why: 'passphrase not provided by client' });       // 手機連過來卻被拒絕：要說原因，不能一直寫「等待」
  await t.see('沒有 Passphrase，或是填錯了');
  await t.shot('help-refused');
  await stage('phone', { who });
  await t.see('手機已連上');
  await t.see('Twitch 已收到畫面', 25_000);
  await stage('history', { who });
  await t.see('網路穩定');
  await t.shot('help-trial');
  await t.click('完成試播');
  await t.see('觀眾還看不到你的畫面');
  await stage('phone', { who, gone: true });
  await t.see('過幾秒觀眾就能看到', 25_000);                           // 手機真的停了，才會改成自動開播
  await stage('phone', { who });                                       // 下一次：按開始就自動開播
  await t.see('直播順暢', 20_000);
  await t.shot('live-ok');
  await t.click('暫離');
  await t.see('暫離中');
  await t.click('我回來了');
  await t.see('直播順暢');
  await stage('force', { who, state: 'error' });
  await t.see('無法連到 Twitch', 20_000);
  await stage('force', { who });
  await t.see('直播順暢', 20_000);
  await stage('phone', { who, kbps: 0 });                              // 斷線：先是沒有資料，連線才不見
  await t.see('收不到手機畫面', 20_000);
  await stage('phone', { who, gone: true });
  await t.see('手機斷線', 20_000);
  await t.shot('live-lost');
  await stage('phone', { who });
  await t.see('直播順暢', 20_000);
  await t.click('結束直播');
  await t.see('要結束直播嗎？');
  await t.click('結束直播');
  await t.see('觀眾還看不到你的畫面');                                 // 「手機已連上」在下面的「最近動態」裡本來就有，不能拿來等
  assert.equal((await stage('channel', { who })).air, 'off');

  await t.tab('設定');
  await t.fill('Twitch 頻道名稱', 'https://www.twitch.tv/irltest');
  await t.inside('Twitch 頻道名稱', '.btn');
  await t.see('已儲存');
  await t.tab('直播');
  await t.see('<img src=x onerror=alert(1)>', 20_000);                 // 聊天室的內容原樣顯示成文字
  await t.click('简体');
  await t.see('手机已连上');
  await t.click('繁體');
  await t.click('登出');
  await t.see('帳號或 Email');
  await t.fill('帳號', 'xiaoming');
  await t.fill('密碼', 'wrong wrong wrong');
  await t.click('登入', 'button.main');
  await t.see('帳號或密碼不正確');
  await t.fill('密碼', PASS);
  await t.click('登入', 'button.main');
  await t.see('手機已連上');
  t.clean();

  const m = await Tab.open();                                          // 手機：Moblin 裡的瀏覽器第一次打開
  await m.goto(setup.webBrowser.home);
  await m.see('手機已連上');
  assert.equal(await m.run('() => location.href'), `${LIVE}/`);
  await m.tab('設定');
  await m.see('請輸入密碼');
  await m.fill('密碼', PASS);
  await m.click('確定');
  await m.see('已連接的裝置');
  m.clean();
  const again = await Tab.open();                                      // 同一個登入碼不能用第二次
  await again.goto(setup.webBrowser.home);
  await again.see('帳號或 Email');
});

const UNCHECKED = '有人登入或忘記密碼時沒有通過 Cloudflare 的驗證（沒有權杖）';       // 下面故意有兩次

await test('登入頁的 Cloudflare 驗證', async () => {
  await stage('user', { name: 'tina', nick: '小蒂' });
  await stage('human', { on: true });
  const enter = async t => { await t.fill('帳號', 'tina'); await t.fill('密碼', PASS); await t.click('登入', 'button.main'); };
  const open = async (more = {}, code = TURNSTILE) => {
    const t = await Tab.open(more);
    if (code) await t.replace(CLOUDFLARE, code);
    await t.goto(`${LIVE}/`);
    await t.see('帳號或 Email');
    return t;
  };

  const t = await open(), asked = () => t.until('驗證', '() => window.check && check.asked && (({ sitekey, action, size, theme, language }) => [sitekey, action, size, theme, language])(check.asked)');
  assert.deepEqual(await asked(), ['0x4TestSiteKey', 'login', 'flexible', 'light', 'zh-tw']);
  assert.deepEqual(await audit(t, '登入', [390, 768, 1280]), []);
  await t.size(390, 844);
  await t.shot('login-human');
  await t.click('简体');
  await t.until('換成簡體', "() => check.asked.language === 'zh-cn' && check.removed === 1");          // 舊的有收掉
  await t.click('繁體');
  await t.until('換回繁體', "() => check.asked.language === 'zh-tw' && check.removed === 2");
  await t.fill('帳號', 'tina');
  await t.fill('密碼', 'not the password');
  await t.click('登入', 'button.main');
  await t.see('帳號或密碼不正確');
  await enter(t);                                                      // 權杖只能用一次：打錯密碼之後，會自己再拿一個新的
  await t.see('到 Moblin 按「開實況」');
  assert.deepEqual([(await stage('entered')).how, await t.run('() => check.removed')], ['login', 3]);
  t.clean(CLOUDFLARE);

  const dark = await open({ dark: true });                             // 深色：直接指定，而且那一格要標成淺色，不然出現的時候會先閃一塊白底
  assert.deepEqual(await dark.until('深色的驗證', "() => window.check && check.asked && [check.asked.theme, getComputedStyle(document.querySelector('.human')).colorScheme]"), ['dark', 'light']);
  const small = await open({ width: 320 });                            // 放不下 300 像素：改用小的那一種
  await small.until('小的驗證', "() => window.check && check.asked && check.asked.size === 'compact'");
  assert.deepEqual(await audit(small, '登入', [320, 250]), []);

  const slow = await open({ inject: 'window.slow = true' });           // 還在驗證就按登入：等它
  await enter(slow);
  await sleep(1500);
  assert.ok((await slow.text()).includes('帳號或 Email'));
  await slow.run('() => check.pass()');
  await slow.see('到 Moblin 按「開實況」');
  assert.equal((await stage('entered')).how, 'login');

  const stuck = await open({ inject: 'window.slow = true' });          // 一直沒有結果：最多等 8 秒，還是讓人登入
  await enter(stuck);
  await stuck.see('到 Moblin 按「開實況」');
  assert.equal((await stage('entered')).how, 'login-unchecked');

  const blocked = await open({}, '');                                  // Cloudflare 連不上：不留空白，也不用等
  await blocked.until('不留空白', "() => document.querySelector('.human').hidden");
  const t0 = Date.now();
  await enter(blocked);
  await blocked.see('到 Moblin 按「開實況」');
  assert.ok(Date.now() - t0 < 6000, `等了 ${Date.now() - t0} 毫秒`);
  assert.equal((await stage('entered')).how, 'login-unchecked');

  await stage('human', { on: true, spare: 0 });                        // 這種登入一小時只有幾次，用完就要說清楚
  const full = await open({}, '');
  await enter(full);
  await full.see('請先完成上面的 Cloudflare 驗證');
  await full.shot('login-human-full');
  await stage('human', { on: false });
  const off = await open({});
  await enter(off);
  await off.see('到 Moblin 按「開實況」');
  off.clean();                                                         // 沒有啟用：完全不會連到 Cloudflare
  assert.deepEqual(logs.filter(l => l.includes(UNCHECKED)).map(l => l.match(/剩 (\d+) 次$/)[1]), ['19', '18']);      // 管理的人看得到有幾次
});

await test('自己註冊：先試用，再申請，管理員同意之後變成完整的網站', async () => {
  const door = async (more = {}) => { const t = await Tab.open(more); await t.replace(CLOUDFLARE, TURNSTILE); return t; };
  const a = await Tab.open({ width: 1280, height: 900 }), t = await door();
  await a.goto(`${ADMIN}/`);
  await a.see('目前沒有開放註冊');
  assert.ok(await a.run("() => [...document.querySelectorAll('#signup button')].find(b => b.textContent === '開放註冊').disabled"));      // 沒有 Cloudflare 的驗證就不能開放
  await a.see('要先設定 Cloudflare Turnstile');
  await stage('human', { on: true });
  await stage('mail', { on: false });
  await a.see('要先設定寄信用的信箱');                                  // 少一樣都不行。管理頁每 5 秒更新一次
  for (const [path, words] of [['/join', '目前沒有開放註冊'], ['/forgot', '忘記密碼時，請聯絡管理員協助重設：\nsupport@irl.test']]) {
    await t.goto(LIVE + path);
    await t.see(words);
    assert.deepEqual(await audit(t, words, [250, 390]), []);
  }
  await t.click('前往登入');
  await t.see('忘記密碼時，請聯絡管理員協助重設：\nsupport@irl.test');      // 問題回報的信箱
  await t.see('手機斷線，直播不中斷');                                   // 首頁：沒有登入也看得到這裡在做什麼、怎麼開始用
  await t.see('目前沒有開放註冊');
  await t.gone('怎麼開始使用');                                          // 步驟的第一步就是註冊
  assert.ok(!(await t.run("() => document.querySelector('.go .btn')")));
  await t.size(390, 640);                                               // 手機上，表單在很下面
  await t.click('登入', '.have button');
  assert.equal(await t.run("() => document.activeElement.autocomplete"), 'username');
  await t.until('帶到登入的表單', "() => { const r = document.querySelector('form.enter.here').getBoundingClientRect(); return r.top >= 0 && r.top < 60; }");
  await t.size(390, 844);

  await stage('mail', { on: true });
  await a.gone('要先設定寄信用的信箱');
  await a.click('開放註冊');
  await a.see('目前開放註冊');
  await a.see('人數沒有限制');
  await a.see('封註冊用的驗證碼，最多可以寄 500 封');
  const reach = async words => {
    await a.gone('已儲存');
    await a.fill('你的聯絡方式', words);
    await a.press('儲存', "() => [...document.querySelectorAll('#signup button')].find(b => b.textContent === '儲存')", []);
    await a.see('已儲存');
  };
  const notice = async (to, words) => {
    await a.gone('已儲存');
    await a.fill('有人申請直播時，通知寄到', to);
    await a.click('儲存，並寄一封測試信');
    await a.see(words);
  }, kept = () => a.run("() => document.querySelector('#door input[type=email]').value");
  await notice('boss@irl', '這個 Email 無法使用');
  await stage('mail', { on: true, closed: true });
  await notice('boss@irl.test', '測試信寄不出去，所以沒有更改');
  await a.goto(`${ADMIN}/?again`);
  await a.see('有一封信寄不出去');
  assert.equal(await kept(), '');
  await stage('mail', { on: true });
  await notice('Boss@irl.test', '測試信寄出去了，請到信箱看看');
  const told = await stage('letter', { to: 'boss@irl.test' });
  assert.deepEqual([told.title, told.count, await kept()], ['IRL 中繼站：申請的通知會寄到這裡', 1, 'boss@irl.test']);
  await notice('', '測試信寄出去了，請到信箱看看');                      // 留空：寄到原本的
  assert.deepEqual([(await stage('letter', { to: 'support@irl.test' })).title, await kept()], ['IRL 中繼站：申請的通知會寄到這裡', '']);
  await reach(`https://discord.gg/${'x'.repeat(80)}`);
  const thin = await door({ width: 320 }), found = [];                 // 驗證的大小在打開的時候就決定了，所以窄的另外開
  for (const [path, name] of [['/', '首頁，開放註冊'], ['/join', '註冊']]) {
    await thin.goto(LIVE + path);
    await thin.until('小的驗證', "() => window.check && check.asked && check.asked.size === 'compact'");
    found.push(...await audit(thin, name, [320, 250]));
  }
  await reach('hello@irl.test');
  await t.goto(`${LIVE}/`);
  await t.see('能不能直播由管理員決定');
  await t.see('歡迎聯絡管理員：\nhello@irl.test');
  assert.equal(await t.run("() => document.querySelector('.reach a').href"), 'mailto:hello@irl.test');
  found.push(...await audit(t, '首頁，開放註冊', [390, 768, 1000, 1280]));
  for (const w of [768, 1000, 1280, 390]) { await t.size(w, w > 400 ? 900 : 844); await sleep(200); await t.shot(`front-${w}`); }
  await t.click('註冊帳號');
  await t.see('可以先用示範資料試用每個頁面');
  found.push(...await audit(t, '註冊', [390, 768, 1280]));
  await t.size(390, 844);
  await t.shot('join');
  const free = () => t.run("() => document.querySelectorAll('form').forEach(f => { f.noValidate = true; })"), send = async (to, words) => { await t.fill('Email', to); await t.click('寄驗證碼', 'button.main'); await t.see(words); };
  await free();
  await send('olive@irl', '這個 Email 無法使用');
  await stage('mail', { on: true, closed: true });
  await send('early@irl.test', '現在無法寄信');
  await a.see('有一封信寄不出去（SMTPSenderRefused 451）');
  found.push(...await audit(a, '寄不出去', [390, 1280]));
  await a.size(1280, 900);
  await stage('mail', { on: true });
  await send('Olive@irl.test', '我們寄了一封信到 Olive@irl.test');
  assert.equal(await t.run("() => document.activeElement.autocomplete"), 'one-time-code');
  await a.gone('有一封信寄不出去');
  found.push(...await audit(t, '輸入驗證碼', [390, 768, 1280]));
  await t.size(390, 844);
  await t.shot('join-code');
  await t.fill('帳號', 'olive');
  await t.click('重新寄一次，或換一個 Email');                          // 回上一步：填過的都還在
  await t.click('寄驗證碼', 'button.main');
  await t.see('剛剛才寄過一封信，請等');
  await t.click('我已經收到驗證碼了');
  assert.equal(await t.run("() => document.querySelector('[autocomplete=username]').value"), 'olive');
  await t.send('Page.reload');                                         // 手機切到信箱 App 再回來，頁面重新載入了
  await t.see('我們寄了一封信到 Olive@irl.test');
  await free();
  const letter = await stage('letter', { to: 'olive@irl.test' });
  assert.equal(letter.title, `IRL 中繼站：驗證碼 ${letter.code}`);
  await t.fill('帳號', 'olive');
  await t.fill('密碼', 'too short');
  for (const [code, words] of [[letter.code === '123456' ? '654321' : '123456', '驗證碼不正確'], [` ${letter.code.slice(0, 3)} ${letter.code.slice(3)}`, '密碼要 12 到 128 個字元']]) {
    await t.fill('驗證碼', code);
    await t.click('註冊', 'button.main');
    await t.see(words);
  }
  await t.fill('密碼', PASS);
  await t.click('註冊', 'button.main');
  await t.see('你正在試用', 20_000);
  assert.deepEqual([(await stage('entered')).how, await t.run("() => sessionStorage.getItem('sent')")], ['join', null]);

  // 示範的直播頁：選一種情況，或按真的那些按鈕，都只在這一頁裡變
  const chosen = words => t.until(`選了「${words}」`, "w => document.querySelector('.s-demo input:checked').parentElement.textContent === w", [words]), tv = words => t.until(`觀眾看到「${words}」`, "w => document.querySelector('.tv').textContent === w", [words]);
  await sign(t, '直播順暢');
  await tv('你的鏡頭畫面');
  await t.see('今天要去哪裡？');
  await t.see('手機斷線，共 34 秒');
  found.push(...await audit(t, '示範'));
  await t.size(390, 844);
  await t.shot('trial-live');
  for (const [pick, title, seen] of [['訊號變弱', '訊號變弱', '畫面變得模糊'], ['手機斷線', '手機斷線', '馬上回來'], ['還沒開始', '準備好了', '目前離線'], ['試播', '試播成功', '目前離線'], ['直播順暢', '直播順暢', '你的鏡頭畫面']]) {
    await t.click(pick, '.s-demo label');
    await sign(t, title);
    await tv(seen);
  }
  await t.click('暫離', '.acts button');
  await sign(t, '暫離中');
  await chosen('暫離');
  await tv('馬上回來');
  await t.click('我回來了', '.acts button');
  await sign(t, '直播順暢');
  await t.click('結束直播', '.acts button');
  await t.click('結束直播', 'dialog button');
  await sign(t, '準備好了');
  await chosen('還沒開始');

  await t.tab('功能');
  await t.see('設定不會儲存');
  await t.turnOn('連線狀態');
  await t.until('預覽跟著變', "() => document.querySelector('.prev').textContent.includes('Mbps')");
  assert.ok(!(await t.text()).includes('需要先連接手機定位'));
  await t.tab('懶人包');
  await t.see('申請通過之後，就能在這裡操作');
  assert.deepEqual(await t.run("() => [document.querySelectorAll('.steps input').length, document.querySelector('.pickers').textContent.includes('中國'), [...document.querySelectorAll('.faq summary')].some(q => q.textContent.includes('中國'))]"), [0, false, false]);      // 電腦打不開 Twitch的走法，審核通過才看得到
  await t.click('要，用電腦的 OBS', '.pick label');
  assert.ok(await t.run("() => document.querySelectorAll('.path .new').length > 0 && document.querySelectorAll('.steps .new').length > 0"));      // 換了選項，變的地方會亮一下

  await t.click('申請直播', '.hint button');
  await t.see('你想怎麼使用');
  found.push(...await audit(t, '申請'));
  await t.size(390, 844);
  await t.fill('Twitch 頻道名稱', 'https://www.twitch.tv/olive_test?sr=a');
  await t.fill('你想怎麼使用', '週末騎車\n<img src=x onerror=alert(1)>');
  await t.see('可以不填，管理員會寄信到你的 Email');                    // 有 Email 就聯絡得到
  await t.run("() => document.querySelector('form').noValidate = true");
  await t.click('送出申請');
  await t.see('請先勾選「我已閱讀並了解以上說明」');
  await t.click('我已閱讀並了解以上說明', 'label');
  await a.run("() => { const now = Date.now; Date.now = () => now() + 60_000; Object.defineProperty(document, 'hidden', { value: true, configurable: true }); }");      // 管理頁開著，人在看別的分頁
  await t.click('送出申請');
  await t.see('有結果的時候，也會寄信到 olive@irl.test');
  await t.shot('trial-ask');
  const asked = t.replies.map(([, url]) => new URL(url).pathname).filter(p => p.startsWith('/api/me/') && !['/api/me/ask', '/api/me/features'].includes(p));
  assert.deepEqual(asked, []);                                         // 試用的時候，什麼都沒有送出去

  // 管理頁：不同意，要寫得出原因；改過再送一次，同意之後那一頁自己變成完整的
  await a.until('標題上有幾件', "() => document.title === '（1）中繼站管理'");
  await a.run('() => { delete document.hidden; }');
  await a.see('等你審核的申請（1）');
  await a.see('twitch.tv/olive_test');
  await a.see('<img src=x onerror=alert(1)>');
  await a.see('olive@irl.test');
  found.push(...await audit(a, '審核'));
  await a.size(1280, 900);
  await a.shot('admin-asks');
  await a.click('不同意');
  await a.fill('原因', '請寫清楚用途');
  await a.shot('admin-refuse');
  await a.click('不同意', 'dialog button.main');
  await a.gone('等你審核的申請');
  const back = () => t.run("() => document.dispatchEvent(new Event('visibilitychange'))");
  await back();
  await t.see('管理員的說明：請寫清楚用途');
  assert.equal((await stage('letter', { to: 'olive@irl.test' })).title, 'IRL 中繼站：你的申請沒有通過');
  await t.fill('你想怎麼使用', '週末騎車時直播');
  await t.click('我已閱讀並了解以上說明', 'label');
  await t.click('更新申請');
  await t.see('申請審核中');
  await a.see('週末騎車時直播');
  await a.click('同意', '#waiting button');
  assert.equal(await a.run("() => document.querySelector('dialog select').value"), 'out');
  await a.click('同意', 'dialog button.main');
  await a.see('已同意');
  await a.press('管理', "() => [...document.querySelectorAll('#users tr')].find(r => r.textContent.startsWith('olive')).querySelector('button')", []);
  await a.see('週末騎車時直播');                                         // 申請時填的，之後還看得到
  found.push(...await audit(a, '管理一位使用者'));
  await a.size(1280, 900);
  await a.shot('admin-manage');
  await a.click('關閉');
  await a.see('已生效');                                                // 新的頻道已經放進 MediaMTX 的設定
  await back();
  await t.see('管理員已經允許你的帳號直播');
  assert.equal((await stage('letter', { to: 'olive@irl.test' })).title, 'IRL 中繼站：你可以開始直播了');
  await t.shot('trial-done');
  await t.click('前往「懶人包」');
  await t.see('下載場景檔');                                             // 試用時選了要用電腦，這裡也記得
  await t.click('不用，只用手機', '.pick label');
  await t.click('產生手機設定');
  assert.ok((await link(t, 'moblin://?')).length > 100);
  await t.goto(`${LIVE}/?again`);
  await sign(t, '還沒填寫金鑰');
  await t.see('這條街看起來好好吃');                                    // 申請時填的 Twitch 頻道，直接拿來用
  assert.ok(!(await t.text()).includes('管理員已經允許你的帳號直播'));                 // 只說一次
  assert.ok(!(await a.run('() => document.documentElement.outerHTML')).includes('correct horse'));

  // 反悔的人：自己刪掉帳號
  const g = await stage('guest', { name: 'peter' }), p = await Tab.open({ cookie: g.cookie });
  await p.goto(`${LIVE}/#ask`);
  await p.click('刪除帳號');
  await p.click('刪除帳號', 'dialog button.risk');
  await p.see('帳號或 Email');
  await stage('guest', { name: 'quinn' });
  await a.until('名單上有 quinn', "() => document.querySelector('#guests').textContent.startsWith('quinn')");
  await a.click('只有註冊、還不能直播的人（1）');
  await a.see('還沒申請');
  await a.fill('你的聯絡方式', '打到一半');
  await stage('guest', { name: 'ruth' });
  await a.see('ruth');                                                 // 又有人註冊：展開的名單沒有收起來，填到一半的也還在
  assert.equal(await a.run("() => document.querySelector('#door input').value"), '打到一半');
  for (const who of ['quinn', 'ruth']) {
    await a.press(`管理 ${who}`, "who => [...document.querySelectorAll('#guests tr')].find(r => r.textContent.startsWith(who)).querySelector('button')", [who]);
    await a.click('刪除帳號');
    await a.click('刪除', 'dialog button.risk');
    await a.until(`${who} 刪掉了`, "who => !document.querySelector('#guests').textContent.includes(who)", [who]);
  }
  await a.gone('只有註冊、還不能直播的人');
  await reach('');                                                     // 留空：又變回問題回報的信箱
  await p.goto(`${LIVE}/`);
  await p.see('歡迎聯絡管理員：\nsupport@irl.test');
  await a.click('停止開放註冊');
  await a.see('目前沒有開放註冊');
  assert.deepEqual(found, []);
  t.clean(CLOUDFLARE);
  a.clean();
  p.clean();
  await stage('human', { on: false });
});

await test('管理頁：允許誰直播，暫停和恢復', async () => {
  const g = await stage('guest', { name: 'uma' }), f = await stage('user', { name: 'vera', nick: '小薇' }), a = await Tab.open({ width: 1280, height: 900 }), t = await Tab.open({ cookie: g.cookie }), v = await Tab.open({ cookie: f.cookie }), found = [];
  const flip = who => a.press(`${who} 的開關`, "w => document.querySelector(`.sw[aria-label='允許「${w}」直播']`)", [who]), state = who => a.run("w => document.querySelector(`.sw[aria-label='允許「${w}」直播']`)?.checked", who);
  await a.goto(`${ADMIN}/`);
  await a.see('能不能直播由你決定');
  await t.goto(`${LIVE}/`);
  await t.see('你正在試用');
  await a.click('只有註冊、還不能直播的人');
  await flip('uma');
  await a.see('要讓「uma」直播嗎？');
  found.push(...await audit(a, '直接允許', [390, 1280]));
  await a.size(1280, 900);
  await a.shot('admin-allow');
  await a.click('取消', 'dialog button');
  await a.until('取消之後撥回去', "() => !document.querySelector(\"[aria-label='允許「uma」直播']\").checked");
  await flip('uma');
  await a.click('允許直播', 'dialog button.main');                      // 不用等對方申請
  await a.see('已允許直播');
  await a.until('變成使用者', "() => document.querySelector('#users').textContent.includes('uma')");
  assert.equal(await state('uma'), true);
  await t.run("() => document.dispatchEvent(new Event('visibilitychange'))");
  await t.see('你可以開始直播了');
  assert.equal((await stage('letter', { to: 'uma@irl.test' })).title, 'IRL 中繼站：你可以開始直播了');

  await stage('phone', { who: f.who });
  await v.goto(`${LIVE}/`);
  await sign(v, '直播順暢');
  await flip('小薇');
  await a.see('正在進行的直播也會立刻結束');
  await a.fill('原因', '這週主機要維修');
  found.push(...await audit(a, '暫停一個人', [390, 1280]));
  await a.size(1280, 900);
  await a.shot('admin-bar');
  await a.click('暫停直播', 'dialog button.main');
  await a.see('已暫停');
  await stage('phone', { who: f.who, gone: true });
  await sign(v, '你的直播已經暫停');
  await v.see('管理員的說明：這週主機要維修');
  found.push(...await audit(v, '被暫停'));
  await v.size(390, 844);
  await v.shot('barred');
  assert.equal(await state('小薇'), false);
  await a.press('管理', "() => [...document.querySelectorAll('#users tr')].find(r => r.textContent.startsWith('小薇')).querySelector('button')", []);
  await a.see('暫停的原因');
  await a.click('關閉');
  found.push(...await audit(a, '有人暫停', [250, 320, 390, 768, 1280]));
  for (const w of [390, 1280]) { await a.size(w, 900); await sleep(200); await a.shot(`admin-who-${w}`); }
  await flip('小薇');                                                  // 打開就恢復，不用再問
  await a.see('已允許直播');
  await sign(v, '準備好了');
  assert.deepEqual(found, []);
  for (const x of [a, t, v]) x.clean();
});

await test('設定 Email，忘記密碼時自己重設', async () => {
  const f = await stage('user', { name: 'sam', nick: '阿山' }), t = await Tab.open({ cookie: f.cookie }), found = [];
  await t.goto(`${LIVE}/#set`);
  await t.see('還沒有設定。設定之後，可以用 Email 登入');               // 受邀請的人原本沒有
  await t.see('歡迎聯絡管理員：\nsupport@irl.test');
  await t.click('設定 Email');
  found.push(...await audit(t, '設定 Email', [250, 390, 1280]));
  await t.size(390, 844);
  await t.shot('mail-set');
  await t.fill('新的 Email', 'sam@irl.test');
  await t.click('寄驗證碼');
  await t.see('我們寄了一封信到 sam@irl.test');
  found.push(...await audit(t, '設定 Email，輸入驗證碼', [250, 390, 1280]));
  await t.size(390, 844);
  await t.shot('mail-code');
  const { code, title } = await stage('letter', { to: 'sam@irl.test' });
  assert.equal(title, `IRL 中繼站：驗證碼 ${code}`);
  await t.fill('驗證碼', code === '123456' ? '654321' : '123456');
  await t.click('確定');
  await t.see('驗證碼不正確');
  await t.fill('驗證碼', code);
  await t.click('確定');
  await t.see('目前是 sam@irl.test');
  await t.click('登出');

  await t.click('忘記密碼');
  await t.see('請填寫你帳號的 Email');
  found.push(...await audit(t, '忘記密碼'));
  await t.size(390, 844);
  await t.shot('forgot');
  const next = 'another long password', send = async to => { await t.fill('Email', to); await t.click('寄驗證碼', 'button.main'); await t.see(`我們寄了一封信到 ${to}`); };
  await send('nobody@irl.test');                                       // 沒有這個帳號：看起來一樣，但是沒有寄信
  await t.click('重新寄一次，或換一個 Email');
  await send('sam@irl.test');
  found.push(...await audit(t, '忘記密碼，輸入驗證碼'));
  await t.size(390, 844);
  await t.shot('forgot-code');
  const again = await stage('letter', { to: 'sam@irl.test' });
  assert.deepEqual([again.count, again.title], [2, `IRL 中繼站：驗證碼 ${again.code}`]);
  await t.fill('驗證碼', again.code);
  await t.fill('新密碼', next);
  await t.click('儲存新密碼');
  await t.see('到 Moblin 按「開實況」');
  assert.equal((await stage('entered')).how, 'forgot');
  await t.click('登出');
  await t.fill('帳號或 Email', 'Sam@irl.test');
  await t.fill('密碼', next);
  await t.click('登入', 'button.main');
  await t.see('到 Moblin 按「開實況」');

  const c = await Tab.open({ dark: true, inject: remember('cn') });
  await c.goto(`${LIVE}/forgot`);
  await c.fill('邮箱', 'sam@irl.test');
  await c.click('发送验证码', 'button.main');
  await c.see('我们发送了一封邮件到 sam@irl.test');
  assert.match((await stage('letter', { to: 'sam@irl.test' })).title, /^IRL 中转站：验证码 \d{6}$/);
  found.push(...await audit(c, '忘記密碼，簡體'));
  await c.size(390, 844);
  await c.shot('forgot-cn');
  assert.deepEqual(found, []);
  t.clean();
  c.clean();
});

await test('試用：五種寬度、繁簡、深淺', async () => {
  const f = await stage('guest', { name: 'rosa', twitch: 'rosa_test', about: '出國旅行時想讓家人看到', contact: 'Discord：rosa' }), found = [];
  for (const [dark, lang] of [[false, 'tw'], [true, 'cn']]) {
    const t = await Tab.open({ cookie: f.cookie, dark, inject: remember(lang) }), tag = `${lang}${dark ? '-深色' : ''}`;
    for (const page of ['live', 'feat', 'help', 'ask']) {
      await t.goto(`${LIVE}/?${lang}#${page}`);
      await t.until(page, "() => document.querySelector('#page').innerText.length > 200");
      await sleep(800);
      found.push(...await audit(t, `${tag} 試用 ${page}`));
      for (const w of [390, 1280]) { await t.size(w, w > 400 ? 900 : 844); await sleep(200); await t.shot(`${tag}-trial-${page}-${w}`); }
    }
    t.clean();
  }
  assert.deepEqual(found, []);
});

await test('聚合：看得到手機用了幾個網路', async () => {
  const f = await stage('user', { name: 'nina', nick: '小雙', tried: false }), t = await Tab.open({ cookie: f.cookie });
  await stage('phone', { who: f.who, nets: [3100, 1900] });
  await t.goto(`${LIVE}/#help`);
  await t.click('開始試播');
  await t.see('Mbps、2 個網路');
  await stage('phone', { who: f.who, nets: [5000] });                  // 只有一個也能播，但要告訴他少了一個
  await t.see('目前只用到一個網路');
  await t.shot('help-one-of-two');
  await t.tab('直播');
  await t.click('詳細數據');
  await t.see('聚合，1 個網路');
  await stage('phone', { who: f.who, nets: [3100, 1900] });
  await t.see('聚合，2 個網路');
  await t.see('3.1、1.9 Mbps');
  assert.deepEqual(await audit(t, '聚合'), []);
  await stage('phone', { who: f.who });                                // 一般的連線：不提幾個網路
  await t.gone('個網路');
  await t.see('SRT');
  await t.gone('連接埠變動');
  await stage('phone', { who: f.who, moves: 7 });
  await t.see('連接埠變動');
  await t.see('7 次，都已自動接上');
  await stage('phone', { who: f.who, gone: true });
  await sleep(1200);
  await stage('refuse', { why: 'passphrase not provided by client', bonded: true });       // App 同時用兩個網路時，沒有送出 passphrase：要說該怎麼辦
  await sign(t, '聚合連不上');
  await t.see('請到懶人包改用 IRLwhatever');
  assert.deepEqual(await audit(t, '聚合連不上'), []);
  await t.size(390, 844);
  await t.shot('bonded-refused');
  t.clean();
});

await test('連結不能用、沒登入', async () => {
  const t = await Tab.open();
  await t.goto(`${LIVE}/i#${'x'.repeat(43)}`);
  await t.see('這個連結已經失效');
  await t.click('前往登入');
  await t.see('帳號或 Email');
  t.clean();
});

await test('打不開的頁面：說發生什麼事、可以怎麼做，沒有錯誤代碼', async () => {
  const found = [], look = async (t, name, title, lang = 'tw') => {
    await t.see(title);
    const text = await t.run('() => document.body.innerText');
    assert.ok(!/\d|error|found|request/i.test(text), text);
    assert.equal(odd(lang, text), '');
    found.push(...await audit(t, name));
    await t.size(390, 700);
    await t.shot(`oops-${name}`);
  };
  for (const [says, lang, title, back, login] of [['zh-TW', 'tw', '找不到這個頁面', '回到首頁', '帳號或 Email'], ['zh-CN', 'cn', '找不到这个页面', '回到首页', '账号或邮箱']]) {
    const t = await Tab.open({ dark: lang === 'cn', inject: remember(lang) });
    await t.send('Network.setExtraHTTPHeaders', { headers: { 'Accept-Language': says } });
    await t.goto(`${LIVE}/live/404`);
    await look(t, `找不到-${lang}`, title, lang);
    await t.click(back);
    await t.see(login);
    t.clean();
  }
  const t = await Tab.open();
  await stage('break', { name: '/', times: 1 });
  await t.goto(`${LIVE}/`);
  await look(t, '出了問題', '網站暫時出了問題');
  await t.click('再試一次');
  await t.see('帳號或 Email');
  await t.goto(`${ADMIN}/nope`);
  await look(t, '管理頁', '找不到這個頁面');
  await t.click('回到管理頁');
  await t.see('邀請使用者');
  t.clean();
  assert.deepEqual(found, []);
});

await test('功能、定位、浮層、字幕、整頁的暫離畫面', async () => {
  const f = await stage('user', { name: 'amy', nick: '阿美' }), t = await Tab.open({ cookie: f.cookie });
  await t.goto(`${LIVE}/#feat`);
  await t.see('28°C');
  await t.turnOn('文字');
  await t.see('還沒有填寫內容，所以畫面上不會出現。');                   // 打開了卻看不到東西：設定自己展開，並說明原因
  await t.fill('內容', '<b>台北散步</b>');
  await t.press('空白處', "() => document.querySelector('.lead h2')", []);
  await t.until('預覽裡的文字', "() => document.querySelector('.prev').textContent.includes('<b>台北散步</b>')");
  await t.gone('還沒有填寫內容');
  for (const x of ['速度和里程', '地圖', '字幕']) await t.turnOn(x);
  await t.click('連接手機定位');
  const own = new URL(await link(t, 'owntracks:///config?inline=')), config = JSON.parse(atob(own.searchParams.get('inline')));
  assert.deepEqual([config._type, config.url, config.mode], ['configuration', `${LIVE}/loc`, 3]);
  await t.see('還沒收到位置');
  await stage('walk', { who: f.who });
  await t.see('定位正常');                                             // 沒有資料時預覽先放範例，所以不能只看有沒有 km/h
  await t.click('iPhone 的 Moblin', 'label');
  await t.click('產生網址');
  const url = await given(t);
  assert.ok(url.startsWith(`${LIVE}/o#`));
  await t.shot('feat');

  const o = await Tab.open({ width: 1920, height: 1080, inject: MOBLIN });
  await o.goto(url);
  await o.see('<b>台北散步</b>');
  await o.see('台北 28°C');
  await o.see('km/h');
  await o.until('地圖', "() => Boolean(document.querySelector('.map canvas')) && !document.querySelector('.map').hidden", [], 30_000);
  await o.until('圖資', '() => performance.getEntriesByType("resource").some(e => e.name.endsWith("/tiles/taiwan.pmtiles"))', [], 30_000);
  await stage('break', { name: 'map/maplibre-gl.mjs' });
  const poor = await Tab.open({ width: 640, height: 360 });            // 地圖的程式第一次載不到，過幾秒自己再試
  await poor.goto(url.replace('/o#', '/o?only=map#'));
  await poor.until('第二次載到的地圖', "() => Boolean(document.querySelector('.map canvas'))", [], 30_000);
  assert.ok(poor.replies.some(([s, u]) => s === 503 && u.includes('maplibre-gl.mjs')), JSON.stringify(poor.replies));
  await sleep(2500);
  assert.ok(o.replies.filter(([s, u]) => s === 206 && u.endsWith('/tiles/taiwan.pmtiles')).length >= 1, JSON.stringify(o.replies.filter(([, u]) => u.includes('/tiles/'))));
  assert.deepEqual(await o.run('() => moblin.asked'), { speechToText: {} });
  await speak(o, '大家好，今天在台北車站附近散步，等一下要去吃牛肉麵，再走去河邊看夕陽');
  await o.see('大家好，今天在台北車站');
  await sleep(1100);
  await o.shot('overlay');
  const [lines, seen] = await o.run(`() => {
    const e = document.querySelector('.cap span'), all = document.createRange(), line = parseFloat(getComputedStyle(e).lineHeight);
    all.selectNodeContents(e);
    return [all.getBoundingClientRect().height, e.getBoundingClientRect().height].map(h => Math.round(h / line * 10) / 10);
  }`);
  assert.ok(lines > 2 && seen === 2, `字幕有 ${lines} 行，露出 ${seen} 行`);                          // 只露出最後兩行，不會有半行
  assert.deepEqual(...await o.run("() => [document.querySelector('.map canvas'), document.querySelector('.map')].map(e => [e.clientWidth, e.clientHeight])"), '地圖要填滿它的框');
  assert.deepEqual(await crossed(o), []);
  await t.inside('文字', 'input.sw');
  await o.gone('台北散步');                                            // 網頁上關掉，畫面馬上跟著變
  const only = await Tab.open({ width: 600, height: 200 });
  await only.goto(url.replace('/o#', '/o?only=weather#'));
  await only.see('台北 28°C');
  assert.ok(!(await only.text()).includes('km/h'));
  const away = await Tab.open({ width: 1920, height: 1080 });
  await away.goto(url.replace('/o#', '/o?only=away#'));
  await away.see('暫時離開，馬上回來');
  await away.see('已離開 00:0');
  await away.shot('overlay-away');
  const tall = await Tab.open({ width: 1080, height: 1920, inject: MOBLIN });
  await tall.goto(url);
  await tall.see('台北 28°C');
  await sleep(1500);
  await speak(tall, '大家好，今天在台北車站附近散步，等一下要去吃牛肉麵');
  await sleep(1100);
  await tall.shot('overlay-portrait');
  assert.deepEqual(await crossed(tall), []);
  for (const x of [o, tall]) assert.deepEqual(await fitted(x), [false, 1], '平常的大小就放得下，不用折行或縮小');
  for (const x of [t, o, only, away, tall]) x.clean();
});

await test('字體大小、聊天室指令、容易填錯的開場文字', async () => {
  const f = await stage('user', { name: 'leo', nick: '小李', auto: 0 }), t = await Tab.open({ cookie: f.cookie });
  await t.goto(`${LIVE}/#feat`);
  await t.see('28°C');
  assert.ok(!(await t.text()).includes('開場、暫離和收播畫面'), '只用手機直播時，用不到 OBS 的畫面');
  await t.click('iPhone 的 Moblin', 'label');
  await t.click('產生網址');
  const url = await given(t), o = await Tab.open({ width: 1920, height: 1080, inject: MOBLIN }), tall = await Tab.open({ width: 1080, height: 1920, inject: MOBLIN });
  for (const x of [o, tall]) {
    await x.goto(url);
    await x.see('台北 28°C');
  }
  const big = (x, css) => x.run("css => parseFloat(getComputedStyle([...document.querySelectorAll(css)].find(e => e.textContent.includes('28°C'))).fontSize)", css);
  const was = [await big(o, '.chip'), await big(t, '.prev b')];
  await t.inside('天氣', 'summary');
  for (const [size, k] of [['s', .75], ['l', 1.35], ['xl', 1.8]]) {                 // 直播畫面馬上跟著變，預覽的比例也一樣
    await t.choose('字體大小', size);
    await o.until(`字體 ${size}`, "s => Boolean(document.querySelector(`.chip[data-size=${s}]`))", [size]);
    await t.until(`預覽 ${size}`, "s => Boolean(document.querySelector(`.prev b[data-size=${s}]`))", [size]);
    assert.deepEqual([await big(o, '.chip') / was[0], await big(t, '.prev b') / was[1]].map(x => Math.round(x * 100) / 100), [k, k]);
  }
  await stage('phone', { who: f.who });
  await stage('walk', { who: f.who });
  const send = (path, data = {}) => t.run(`async (path, data) => {
    const { csrf } = await (await fetch('/api/me')).json();
    const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF': csrf }, body: JSON.stringify(data) });
    if (!r.ok) throw new Error(path + ' ' + r.status);
  }`, path, data);
  for (const [name, opt] of Object.entries({ clock: {}, status: { show: 'both' }, speed: {}, text: { text: '今天從台北車站走到大稻埕' }, cap: {}, alert: {} })) {
    await send('/api/me/feature', { name, on: true, opt: { size: 'xl', ...opt } });                 // 全部打開，全部用特大
  }
  for (const x of [o, tall]) {
    await x.until('字幕打開了', '() => Boolean(moblin.onmessage)');
    await speak(x, '大家好，今天在台北車站附近散步，等一下要去吃牛肉麵，再走去河邊看夕陽');
    for (const wide of ['0', '.12em']) {                               // 每台裝置的字型寬度不一樣
      await x.run("w => { document.body.style.letterSpacing = w; }", wide);
      await send('/api/me/alert');                                     // 通知只出現 8 秒，它在的時候也不能疊到
      for (const what of ['km/h', 'Mbps', '大稻埕', '測試', '看夕陽']) await x.see(what);
      await sleep(1200);
      assert.ok((await x.text()).includes('測試'), '通知還在畫面上');
      assert.deepEqual([await crossed(x), await cut(x, '.chip')], [[], []], `字寬 ${wide}：不能疊在一起、被切掉或超出畫面`);
      assert.ok((await fitted(x))[1] >= (x === o ? .5 : .6), JSON.stringify(await fitted(x)));       // 直的畫面放得下比較大的字
      assert.deepEqual(await x.run("() => [...document.querySelectorAll('.w')].filter(e => e.getClientRects().length > 1).map(e => e.textContent)"), [], '數字和單位不能拆開');
      await x.shot(`overlay-xl-${x === o ? 'wide' : 'tall'}-${wide}`);
    }
  }
  assert.deepEqual(await o.run(`async all => {
    const { pieces } = await import(document.querySelector('script[type=module]').src.replace(/[^/]*$/, 'fit.js'));
    return all.map(x => pieces(x).map(p => p.nodeType ? '[' + p.textContent + ']' : p).join(''));
  }`, ['台北 -3°C ❄️ 雪', 'Phra Nakhon Si Ayutthaya 31°C ⛅ 多雲', '12/25（五）21:38', '↑ 5.0 Mbps　延遲 40 ms', '7.2 km/h　今天 3.4 公里']),
    ['台北 [-3°C] [❄️ 雪]', 'Phra Nakhon Si Ayutthaya [31°C] [⛅ 多雲]', '[12/25（五）][21:38]', '[↑ 5.0 Mbps]　[延遲 40 ms]', '[7.2 km/h]　[今天 3.4 公里]']);
  await t.goto(`${LIVE}/?all#feat`);                                   // 預覽也一樣
  await t.until('預覽', "() => document.querySelectorAll('.prev b').length >= 5");
  assert.deepEqual(await cut(t, '.prev b'), []);
  assert.deepEqual(await crossed(t, '.prev b'), []);
  await t.shot('feat-size');

  await t.goto(`${LIVE}/#set`);
  await t.inside('聊天室指令', 'input.sw');
  await t.see('請先填寫 Twitch 頻道名稱');
  assert.equal(await t.run("() => [...document.querySelectorAll('.hd')].find(s => s.textContent.startsWith('聊天室指令')).querySelector('input').checked"), false);
  await t.fill('Twitch 頻道名稱', 'leo_tw');
  await t.inside('Twitch 頻道名稱', 'button');
  await t.see('已儲存');
  await t.inside('聊天室指令', 'input.sw');
  const on = () => t.until('聊天室指令打開了', "() => { const s = [...document.querySelectorAll('.hd')].find(s => s.textContent.startsWith('聊天室指令')); return s && s.querySelector('input:checked:not(:disabled)'); }");
  await on();
  await t.shot('orders');
  const cmds = () => t.run("() => Object.fromEntries([...document.querySelectorAll('.set .cmds dt')].map(e => [e.textContent, e.nextElementSibling.textContent]))"), alone = await cmds();
  assert.deepEqual([Object.keys(alone), alone['!brb']], [['!start', '!brb', '!back', '!stop'], '暫離，觀眾會看到「馬上回來」的畫面。']);          // 只用手機直播：沒有 OBS 可以重新連接
  await t.click('手機搭配電腦的 OBS', 'label');
  await t.until('換成有電腦的', "() => document.querySelector('.set input[type=radio]:checked')?.closest('label').querySelector('b').textContent === '手機搭配電腦的 OBS'");
  assert.deepEqual(await t.run("() => [...document.querySelectorAll('.set .cards small')].map(x => x.textContent.match(/填在(.*)。/)[1])"), ['這個網站', ' OBS 裡', '這個網站']);      // 選錯的話，會以為 OBS 填過金鑰就可以了
  await t.goto(`${LIVE}/?again#set`);
  await on();                                                          // 重新打開這一頁，還是開著的
  const both = await cmds();
  assert.deepEqual([Object.keys(both), both['!brb'].includes('不是「馬上回來」')], [['!start', '!brb', '!back', '!f', '!stop'], true]);
  assert.deepEqual(await audit(t, '聊天室指令'), []);
  await t.tab('功能');
  await t.inside('開場、暫離和收播畫面', 'summary');
  await t.fill('開場畫面的文字', '!start');
  await t.press('空白處', "() => document.querySelector('.lead h2')", []);
  await t.see('已儲存');
  await t.goto(`${LIVE}/?once-more#feat`);
  await t.inside('開場、暫離和收播畫面', 'summary');
  await t.see('不是指令');
  for (const x of [t, o, tall]) x.clean();
});

await test('自己的「馬上回來」圖片，追隨和訂閱通知', async () => {
  const f = await stage('user', { name: 'ivy', nick: '小艾' }), t = await Tab.open({ cookie: f.cookie }), file = join(tmpdir(), 'picture.png');
  await t.goto(`${LIVE}/#set`);
  writeFileSync(file, png(640, 480, (x, y) => (y < 300 ? [250 - y / 3, 150 + y / 6, 90 + y / 3] : [30, 90 + (x + y) % 40, 130])));
  const look = shape => t.until(`選好${shape}的對話框`, "s => document.querySelector('dialog canvas') && document.querySelector('dialog input:checked').closest('label').textContent === s", [shape]);
  await t.pick('換成自己的圖片', file);
  await look('橫式');
  assert.deepEqual(await audit(t, '選圖片', [320, 390, 1280]), []);
  await t.size(390, 844);
  await t.shot('picture');
  await t.click('使用這張圖片');
  const shown = () => t.until('自己的圖片', "() => { const i = document.querySelector('.set img.card'); return i && !document.querySelector('dialog') && i.complete && i.naturalWidth > 0; }", [], 30_000);
  await shown();
  assert.deepEqual((await stage('pixels', { at: [] })).size, [1920, 1080]);
  await t.shot('set-picture');
  writeFileSync(file, '這不是圖片');
  await t.pick('更換圖片', file);
  await t.see('這張圖片打不開');
  await t.run(PHOTO);
  await look('直式');
  await t.shot('picture-photo');
  await t.click('使用這張圖片');
  await t.until('換好了', "() => !document.querySelector('dialog')", [], 30_000);
  await shown();
  await photoArrived();
  await t.click('改回內建的畫面');
  await t.see('換成自己的圖片');
  assert.ok(!await t.run("() => document.querySelector('.set img.card')"));

  await t.tab('功能');
  await t.turnOn('追隨和訂閱通知');
  await t.see('請先到「設定」填寫 Twitch 頻道名稱');
  await t.click('連接 Twitch 帳號');
  await t.see('確認那裡的代碼和下面的一樣');
  assert.equal(await t.run("() => document.querySelector('.code').textContent"), 'ABCDEFGH');
  const twitch = await link(t, 'https://www.twitch.tv/activate');
  assert.equal(await t.run("() => document.querySelector('a[href^=\"https://www.twitch.tv/activate\"]').target"), '_blank');
  await t.click('用另一支手機打開？請掃描 QR code');
  await t.inside('追隨和訂閱通知', ':scope > details > summary');         // 打開功能的設定，連接的說明不能跟著收起來
  assert.equal(scan(await t.shot('qr-twitch', await box(t, 'svg.qr'))), twitch);
  assert.deepEqual(await audit(t, '連接 Twitch'), []);
  await t.size(390, 844);
  await t.shot('feat-twitch');
  await stage('agree');
  await t.see('已連接 Twitch 帳號 amy_tw，有人追隨時會顯示通知。', 20_000);
  await t.see('送出測試通知');                                          // 還沒填的頻道名稱，順便填好了
  await t.tab('設定');
  await t.until('順便填好的頻道名稱', "() => [...document.querySelectorAll('.set input')].some(i => i.value === 'amy_tw')");
  await t.fill('Twitch 頻道名稱', 'ivy_tw');
  await t.inside('Twitch 頻道名稱', 'button');
  await t.see('已儲存');
  await t.tab('功能');
  await t.see('「設定」填寫的頻道名稱是 ivy_tw，跟這個帳號不同');
  await t.click('產生網址');
  const o = await Tab.open({ width: 1280, height: 720 });
  await o.goto(await given(t));
  await o.see('28°C');
  await t.click('送出測試通知');
  await t.see('已送出。預覽和直播畫面上會顯示 8 秒');
  await t.until('預覽裡的測試通知', "() => document.querySelector('.prev .alert')?.textContent.includes('這是一則測試通知')", [], 3000);
  await o.see('這是一則測試通知', 5000);
  await o.shot('overlay-alert');
  await o.gone('這是一則測試通知', 12_000);                              // 8 秒後自己收掉
  await stage('follow', { name: '阿寬' });
  await o.see('💜 阿寬 追隨了！');
  await t.shot('feat-followed');
  await stage('phone', { who: f.who });
  await t.tab('直播');
  await t.see('直播順暢', 25_000);
  await t.see('今天去哪裡？');
  await stage('said', { line: '@display-name=阿寬;login=kuan;room-id=1;msg-id=resub;msg-param-cumulative-months=3 :tmi.twitch.tv USERNOTICE #ivy_tw :加油' });
  await o.see('🎉 阿寬 已經訂閱 3 個月！');
  await t.see('🎉 阿寬 已經訂閱 3 個月！');
  await t.see('加油');
  await t.see('💜 阿寬 追隨了！');                                      // 在網站的聊天室也看得到
  await t.shot('live-alert');
  await t.tab('設定');
  await t.see('正在直播，結束之後才能更改這些設定');
  assert.ok(await t.run("() => [...document.querySelectorAll('.set .btn')].find(b => b.textContent === '換成自己的圖片').disabled"));
  await t.tab('功能');
  await t.click('取消連接');
  await t.see('要取消連接 Twitch 帳號嗎？');
  await t.click('取消連接');
  await t.see('需要連接你的 Twitch 帳號');
  t.clean();
  o.clean();
});

await test('聊天室：更新最近動態的時候剛好有人留言，那一則不會不見', async () => {
  const f = await stage('user', { name: 'olga', nick: '阿諾' }), t = await Tab.open({ cookie: f.cookie });
  await t.goto(`${LIVE}/#set`);
  await t.fill('Twitch 頻道名稱', 'olga_tw');
  await t.inside('Twitch 頻道名稱', 'button');
  await t.see('已儲存');
  await t.tab('直播');
  await t.see('今天去哪裡？');
  let on;                                          // 中繼站已經回答了，還在送過來的路上
  const held = new Promise(ok => { on = ok; });
  await t.meet(`${LIVE}/api/me/state`, async id => on(id), 'Response');
  await stage('phone', { who: f.who });            // 手機連上：最近動態多一行，所以頁面會去問一次
  const id = await held;
  await stage('said', { line: '@display-name=阿寬;room-id=1;user-id=2 :kuan!kuan@kuan.tmi.twitch.tv PRIVMSG #olga_tw :剛好現在說的' });
  await t.see('剛好現在說的');
  await t.send('Fetch.continueRequest', { requestId: id });
  await t.send('Fetch.disable');
  await t.until('剛才那一份送到了', "() => document.querySelector('.log')?.textContent.includes('手機已連上')");
  assert.deepEqual(await t.run("() => [...document.querySelectorAll('.chat li')].map(e => e.textContent)"), ['路人甲今天去哪裡？', 'Mei<img src=x onerror=alert(1)>', '阿寬這條街看起來好好吃', '阿寬剛好現在說的']);
  await stage('phone', { who: f.who, gone: true });      // 不然後面的管理頁會說頻寬快滿了
  t.clean();
});

await test('電腦的 OBS：控制頁、自動切場景、中繼站不見了、改成只用手機播', async () => {
  const f = await stage('user', { name: 'bob', nick: '阿凱' }), t = await Tab.open({ cookie: f.cookie, width: 1280, height: 900 });
  await t.goto(`${LIVE}/#help`);
  await t.click('要，用電腦的 OBS', '.pick label');
  await t.click('產生電腦設定');
  const agent = await given(t, 1);
  const overlay = await given(t, 2);
  assert.ok((await given(t, 0)).startsWith('srt://') && agent.startsWith(`${LIVE}/agent#`) && overlay.startsWith(`${LIVE}/o#`));
  const folder = mkdtempSync(join(tmpdir(), 'down-')), file = join(folder, 'irl-obs.json');
  await cdp('Browser.setDownloadBehavior', { behavior: 'allow', downloadPath: folder, browserContextId: t.context });
  await t.click('下載場景檔');
  for (let i = 0; !existsSync(file); i++) { assert.ok(i < 50, '沒有下載到場景檔'); await sleep(100); }
  const text = readFileSync(file, 'utf8'), source = name => JSON.parse(text).sources.find(s => s.name === name).settings;
  assert.deepEqual([source('手機的畫面').input, source('控制頁').url, source('控制頁').webpage_control_level, source('畫面資訊').url, text.includes('{{')], [await given(t, 0), agent, 5, overlay, false]);
  await t.click('已經有自己的場景，或不想用場景檔');
  await t.see('原本的場景都可以繼續用，不用改名');
  await t.shot('help-obs');

  const plain = await Tab.open();                                      // 一般瀏覽器打開控制頁：不能把 OBS 擠掉
  await plain.goto(agent);
  await plain.see('在一般的瀏覽器裡打開不會有作用');
  const o = await Tab.open({ width: 800, height: 600, inject: OBS });
  await o.goto(agent);
  await o.see('已連上中繼站');
  await o.see('可以從網站切換場景、開始和結束直播');
  await o.shot('agent');
  await o.until('在電腦裡存了一份', "async () => (await (await caches.open('obs')).keys()).length > 8");
  await t.tab('直播');
  await t.see('手機還沒連上');
  await stage('phone', { who: f.who });
  await t.see('準備好了');
  await t.click('開始直播');
  await t.see('直播順暢', 20_000);
  await o.until('切到實況', "() => fake.scene === '實況' && fake.streaming");      // OBS 剛接上手機的話，會先看到馬上回來
  assert.ok(!(await fake(o, 'f => f.did')).includes('低碼率'));
  const { air_at } = await stage('channel', { who: f.who });
  await fake(o, 'f => { f.busy = true; }');                            // OBS 忙到一時沒有回答：不能當成它停止串流，把這一場結束掉
  await sleep(8000);
  await fake(o, 'f => { f.busy = false; }');
  await sleep(2000);
  assert.ok(air_at > 0);
  assert.deepEqual(await stage('channel', { who: f.who }).then(c => [c.air, c.air_at]), ['on', air_at]);
  await t.see('直播順暢');
  await t.click('暫離');
  await t.see('暫離中');
  assert.equal(await fake(o, 'f => f.scene'), '暫離');
  await t.click('我回來了');
  await t.see('直播順暢');
  await stage('phone', { who: f.who, gone: true });
  await o.until('切到馬上回來', "() => fake.scene === '馬上回來'", [], 20_000);
  await stage('phone', { who: f.who, tracks: ['H265', 'MPEG-4 Audio'] });               // 換成 H.265：OBS 會重新編碼，所以照樣直播
  await o.until('切回實況', "() => fake.scene === '實況'", [], 25_000);

  await stage('down');                                                 // 中繼站整個連不到：WebSocket 和 HTTPS 都失敗 15 秒，控制頁自己切
  const cut = Date.now();
  await o.until('自己切到馬上回來', "() => fake.scene === '馬上回來'", [], 40_000);
  assert.ok(Date.now() - cut > 12_000, `${Date.now() - cut} 毫秒就切了`);
  await t.see('頁面已斷線');
  await t.shot('live-stale');
  const late = { context: o.context, width: 800, height: 600, inject: OBS }, page = await Tab.open(late), brb = await Tab.open(late);
  await page.goto(agent);                                              // 電腦剛開機、還沒有網路，OBS 就打開了：頁面照樣出來，一直重試
  await page.see('連不到中繼站，正在重試');
  await brb.goto(overlay.replace('/o#', '/o?only=brb#'));
  await brb.see('馬上回來');
  for (const x of [page, brb]) await x.close();
  await stage('up');
  await o.until('中繼站回來了，切回實況', "() => fake.scene === '實況'", [], 60_000);
  await t.see('直播順暢', 40_000);

  t.problems = t.problems.filter(p => !/WebSocket connection/.test(p));                // 斷線那段一定會有的
  o.problems = o.problems.filter(p => !/WebSocket connection/.test(p));
  o.clean();
  await o.close();                                                     // 電腦當掉
  await t.see('只是這裡收不到 OBS 的狀態', 30_000);                      // 「OBS 沒有回應」在「最近動態」裡已經有一筆（剛才中繼站停掉的那段），不能拿來等
  await t.shot('live-noobs');
  await t.click('詳細數據');
  await t.see('1920×1080　H.265');
  await t.click('改用手機直播');
  await t.see('要改用手機直播嗎？');
  await t.see('你的手機現在送的是 H.265，Twitch 不收');
  await t.shot('live-solo-hevc');
  await t.click('改用手機直播');
  await t.see('影像格式不符', 20_000);
  await t.see('直播到 Twitch 需要使用 H.264');
  await stage('phone', { who: f.who, gone: true });
  await sleep(1500);
  await stage('phone', { who: f.who });                                // 在 App 改成 H.264，再按開始
  await t.see('這一場由中繼站直接送', 30_000);
  assert.deepEqual([(await stage('channel', { who: f.who })).mode, (await stage('channel', { who: f.who })).air], ['relay', 'on']);
  t.clean();
  plain.clean();
});

await test('用自己原本的 OBS 場景：在網站選好，就會切換到那些場景', async () => {
  const f = await stage('user', { name: 'rita', nick: '阿如' }), t = await Tab.open({ cookie: f.cookie, width: 1280, height: 900 }), found = [];
  const picked = () => t.run("() => [...document.querySelectorAll('.uses select')].map(s => s.selectedOptions[0].textContent)");
  const pick = (i, name) => t.run("(i, name) => { const s = document.querySelectorAll('.uses select')[i]; s.value = name; s.dispatchEvent(new Event('change')); }", i, name);
  const chosen = (...all) => t.until(`選了 ${all}`, "all => [...document.querySelectorAll('.uses select')].map(s => s.value).join() === all", [all.join()]);
  await t.goto(`${LIVE}/#help`);
  await t.click('要，用電腦的 OBS', '.pick label');
  await t.click('想用自己原本的場景嗎？', 'summary');
  await t.see('控制頁連上之後，這裡會列出你的場景');
  await t.click('產生電腦設定');
  const agent = await given(t, 1), o = await Tab.open({ width: 800, height: 600, inject: `${OBS}; Object.assign(fake, { scene: '主畫面', scenes: ['準備中', '主畫面', '斷線', '休息'] });` });
  await o.goto(agent);
  await o.see('找不到這些場景，所以無法切換：開場、實況');
  await t.until('列出 OBS 的場景', "() => document.querySelectorAll('.uses select').length === 6");        // 不用重新整理
  assert.deepEqual(await picked(), Array(6).fill('不切換'));
  await t.see('要選「實況畫面」，中繼站才會自動切換場景');
  await pick(0, '主畫面');
  await chosen('主畫面', '', '', '', '', '');
  await t.gone('要選「實況畫面」');
  assert.equal(await t.run("() => [...document.querySelectorAll('.uses select')].indexOf(document.activeElement)"), 0);
  await pick(2, '斷線');
  await chosen('主畫面', '', '斷線', '', '', '');
  await pick(3, '斷線');                                                // 一個場景只有一種用途
  await chosen('主畫面', '', '', '斷線', '', '');
  await pick(3, '休息');
  await pick(2, '斷線');
  await chosen('主畫面', '', '斷線', '休息', '', '');
  found.push(...await audit(t, 'help-own'));
  for (const [w, h] of [[390, 844], [1280, 900]]) {
    await t.size(w, h);
    await t.run("() => document.querySelector('.uses').scrollIntoView({ block: 'center' })");
    await t.shot(`help-own-${w}`);
  }
  await o.gone('找不到這些場景', 10_000);                               // 已經自己選過，沒選的就是不用
  await o.run("() => { fake.did = []; fake.go(); }");                   // 照自己原本的方式直播，手機沒有連中繼站：不動它的場景
  await t.tab('直播');
  await t.see('OBS 正在直播，觀眾看到的是實況畫面。如果要用中繼站播出手機的畫面，請到 Moblin');
  found.push(...await audit(t, 'live-absent'));
  for (const [w, h] of [[390, 844], [1280, 900]]) {
    await t.size(w, h);
    await t.shot(`live-absent-${w}`);
  }
  await new Promise(done => setTimeout(done, 5000));
  assert.deepEqual(await o.run('() => [fake.scene, fake.did]'), ['主畫面', []]);
  await o.run("() => { obsstudio.stopStreaming(); }");
  await t.see('連上之後這裡會自動更新');
  await stage('phone', { who: f.who });
  await t.tab('直播');
  await t.see('手機和 OBS 都連上了');
  await t.click('開始直播');
  await sign(t, '直播順暢');
  await stage('phone', { who: f.who, gone: true });
  await o.until('切到自己的場景', "() => fake.scene === '斷線'", [], 30_000);
  await stage('phone', { who: f.who });
  await o.until('切回來', "() => fake.scene === '主畫面'", [], 40_000);
  await o.run("() => { fake.scenes = ['準備中', '主畫面 2', '斷線', '休息']; fake.scene = '主畫面 2'; dispatchEvent(new CustomEvent('obsSceneListChanged')); }");
  await o.see('找不到這些場景，所以無法切換：主畫面');                  // 改了名稱：兩邊都說得出來是哪一個
  await t.goto(`${LIVE}/#live`);
  await t.tab('懶人包');
  await t.click('想用自己原本的場景嗎？', 'summary');
  await t.until('說找不到', "() => document.querySelector('.uses select')?.selectedOptions[0].textContent === '主畫面（OBS 裡找不到）'");
  await stage('phone', { who: f.who, gone: true });                     // 不關掉的話，管理頁會說快要到使用者的上限了
  assert.deepEqual(found, []);
  t.clean();
  o.clean();
});

await test('測延遲的時鐘：電腦自己的時間不準也沒關係，放在 OBS 裡只有時間', async () => {
  const off = "() => { const [h, m, s] = document.getElementById('time').textContent.split(':').map(Number), d = new Date(), is = h * 3600 + m * 60 + s - d.getHours() * 3600 - d.getMinutes() * 60 - d.getSeconds() - d.getMilliseconds() / 1000; return Math.abs(is); }";
  const t = await Tab.open({ width: 1280, height: 720, inject: 'const real = performance.now.bind(performance); performance.now = () => real() + 5_400_000;' }), found = [];       // 快了一個半小時
  await t.goto(`${LIVE}/clock`);
  await t.see('已經跟中繼站對好時間');
  await t.send('Page.bringToFront');                                    // 分頁在後面的話，瀏覽器不會更新畫面
  await t.until('時間是對的', `() => (${off})() < 1.5`);
  found.push(...await audit(t, 'clock'));
  for (const [w, h] of [[1280, 720], [390, 844]]) {
    await t.size(w, h);
    await t.shot(`clock-${w}`);
  }
  const o = await Tab.open({ width: 800, height: 600, inject: OBS });
  await o.goto(`${LIVE}/clock`);
  await o.send('Page.bringToFront');
  await o.until('時間在走', "() => /^\\d\\d:\\d\\d:\\d\\d\\.\\d$/.test(document.body.innerText.trim())");
  await o.shot('clock-obs');
  assert.deepEqual(found, []);
  t.clean();
  o.clean();
});

await test('控制頁沒有連上：說清楚是哪裡，直播中就能補一個', async () => {
  const f = await stage('user', { name: 'gwen', nick: '阿古' }), t = await Tab.open({ cookie: f.cookie, width: 1280, height: 900 }), found = [], live = `${OBS}; Object.assign(fake, { streaming: true, scene: '實況' });`;
  const look = async name => { found.push(...await audit(t, name)); await t.size(390, 844); await t.shot(name); await t.size(1280, 900); };
  const table = () => t.run("() => { const all = [...document.querySelectorAll('dl.data dt')], at = all.findIndex(e => e.textContent === '觀眾看到的延遲'); return at < 0 ? null : all.slice(at + 1, at + 5).map(e => [e.textContent, e.nextElementSibling.textContent].join(' ')); }");
  await t.goto(`${LIVE}/#help`);
  await t.click('要，用電腦的 OBS', '.pick label');
  await t.see('OBS 什麼時候會切換場景？');
  assert.deepEqual(await t.run("() => [...document.querySelectorAll('.when li')].map(e => [...e.children].slice(0, 2).map(x => x.textContent + (x.matches('.on') ? '（亮）' : '')).join(' '))"),
    ['實況 自動（亮）', '低碼率 自動（亮）', '馬上回來 自動（亮）', '暫離 你決定', '開場、收播 你決定']);
  await look('help-scenes');
  await t.click('產生電腦設定');
  const agent = await given(t, 1);
  let o = await Tab.open({ width: 800, height: 600, inject: OBS });
  await o.goto(agent);
  await o.see('已連上中繼站');
  await stage('phone', { who: f.who });
  await t.tab('直播');
  await t.see('手機和 OBS 都連上了');
  await stage('alone', { who: f.who });                                // 還沒開播，控制頁就不見了：不能說 OBS 也連上了，也不能從這裡開始
  await o.close();
  await sign(t, '控制頁沒有連上');
  await t.see('所以不能從這裡開始直播');
  assert.deepEqual(await t.run("() => [...document.querySelectorAll('.acts .btn')].map(b => [b.textContent, b.disabled])"), [['修復步驟', false], ['開始直播', true]]);
  await look('ready-blind');
  o = await Tab.open({ width: 800, height: 600, inject: OBS });
  await o.goto(agent);
  await t.see('手機和 OBS 都連上了', 20_000);
  await t.click('開始直播');
  await sign(t, '直播順暢');
  await t.see('畫面大約比現場晚 8 秒。');                               // 手機 3 秒、OBS 0.5 秒、Twitch 大約 4 秒
  await t.click('詳細數據');
  assert.deepEqual(await table(), ['手機到中繼站 3 秒', '中繼站到 OBS 0.5 秒', 'Twitch 到觀眾（估計） 大約 4 秒', '合計 大約 8 秒']);
  await look('live-late');
  await stage('phone', { who: f.who, kbps: 900, rtt: 6200 });          // 手機的網路在排隊。還沒到 10 秒，所以不會被切斷
  await sign(t, '畫面延遲變長');
  await t.see('觀眾看到的大約比現場晚 11 秒。');
  assert.deepEqual(await table(), ['手機到中繼站 6.2 秒', '中繼站到 OBS 0.5 秒', 'Twitch 到觀眾（估計） 大約 4 秒', '合計 大約 11 秒']);
  await look('live-queue');
  await stage('phone', { who: f.who, kbps: 900, rtt: 12_400 });        // 太晚了，中繼站讓手機重新連線
  await t.see('手機的畫面晚了 12 秒才傳到，已讓手機重新連線');
  await stage('phone', { who: f.who, gone: true });
  await sign(t, '手機斷線');
  await stage('phone', { who: f.who });
  await sign(t, '直播順暢');
  await look('live-queue-over');

  const { air_at } = await stage('channel', { who: f.who });
  await o.close();                                                     // 控制頁又不見了，OBS 還在播
  await sign(t, '控制頁沒有連上');
  await t.see('OBS 還在接收手機的畫面，所以直播應該沒有中斷');
  assert.deepEqual(await t.run("() => [...document.querySelectorAll('.acts .btn')].map(b => [b.textContent, b.disabled])"), [['修復步驟', false], ['改用手機直播', false], ['結束直播', true]]);
  assert.equal(await t.run("() => document.querySelectorAll('.sign .route .n')[2]?.closest('li, .stop, div').textContent.includes('狀態不明')"), true);
  await look('live-blind');
  await t.click('修復步驟');
  await t.see('控制頁是 OBS 裡的一個瀏覽器來源');                       // 直接打開那一段，不用自己找
  await t.click('產生控制頁的網址');
  const hand = await given(t);
  assert.ok(hand.startsWith(`${LIVE}/agent#`) && hand !== agent);
  await look('help-mend');
  o = await Tab.open({ width: 800, height: 600, inject: live });
  await o.goto(hand);
  await o.see('已連上中繼站');
  await t.tab('直播');
  await sign(t, '直播順暢');
  await t.see('產生了新的控制頁網址');
  assert.deepEqual([(await stage('channel', { who: f.who })).air_at, await fake(o, 'f => [f.scene, f.did.includes("stop")]')], [air_at, ['實況', false]], '直播沒有中斷');

  await t.tab('設定');                                                 // 聊天室指令：!f 重新連接畫面，!brb 切到「暫離」
  await t.see('OBS 控制頁');                                           // 補的那一個，可以在這裡移除
  await t.fill('Twitch 頻道名稱', 'gwen_tw');
  await t.inside('Twitch 頻道名稱', 'button');
  await t.see('已儲存');
  await t.inside('聊天室指令', 'input.sw');
  await t.until('打開了', "() => [...document.querySelectorAll('.hd')].find(s => s.textContent.startsWith('聊天室指令'))?.querySelector('input:checked:not(:disabled)')");
  await t.tab('直播');
  await t.see('今天去哪裡？');                                          // 聊天室連上了
  const say = text => stage('said', { line: `@display-name=阿古;room-id=1;user-id=1 :gwen!gwen@gwen.tmi.twitch.tv PRIVMSG #gwen_tw :${text}` });
  await say('!f');
  await t.see('聊天室輸入了 !f，重新連接畫面');
  await say('!fix');
  await t.see('聊天室輸入了 !fix，但是沒有執行：30 秒內只能重新連接一次');
  await say('!brb');
  await o.until('切到暫離', "() => fake.scene === '暫離'");
  await sign(t, '暫離中');
  await t.see('聊天室輸入了 !brb，暫時離開');
  await say('!back');
  await sign(t, '直播順暢');
  await stage('alone', { who: f.who, on: false });
  assert.deepEqual(found, []);
  t.clean();

  const cn = await Tab.open({ cookie: f.cookie, dark: true, inject: remember('cn') });      // 簡體、深色
  await stage('alone', { who: f.who });
  await o.close();
  await cn.goto(`${LIVE}/#live`);
  await cn.see('控制页没有连上', 30_000);
  assert.deepEqual(await audit(cn, '簡體 控制頁'), []);
  await cn.shot('cn-live-blind');
  await cn.click('修复步骤');
  await cn.see('控制页是 OBS 里的一个浏览器源');
  await cn.click('生成控制页的网址');
  await given(cn);
  assert.deepEqual(await audit(cn, '簡體 修復步驟'), []);
  await cn.shot('cn-help-mend');
  await stage('alone', { who: f.who, on: false });
  cn.clean();
});

await test('OBS 控制頁：網路斷了又好，馬上接回去', async () => {
  const f = await stage('user', { name: 'gina', nick: '小金' }), t = await Tab.open({ cookie: f.cookie }), o = await Tab.open({ width: 800, height: 600, inject: OBS });
  await t.goto(`${LIVE}/#help`);
  await t.click('要，但電腦打不開 Twitch', '.pick label');
  await t.see('先完成上一步，網址就會出現在這裡');
  await t.click('產生電腦設定');
  await t.see('這個網址只會顯示一次');
  await o.goto(await given(t, 1));
  await o.see('已連上中繼站');
  await o.run('() => { const W = WebSocket; window.tried = []; window.WebSocket = class extends W { constructor(url) { super(url); tried.push(this); } }; }');
  await stage('down', { silent: true });                               // 送出去就沒有回音，跟線路斷掉的時候一樣
  await o.until('第二次重連也卡住', '() => tried.length > 1 && tried.at(-1).readyState === 0', [], 30_000);
  await stage('up');
  const t0 = Date.now();
  await o.until('接回去', '() => tried.at(-1).readyState === 1', [], 40_000);
  assert.ok(Date.now() - t0 < 8000, `網路好了之後，過了 ${Date.now() - t0} 毫秒才接回去`);      // 等卡住的那一條逾時，要 12 秒
  await o.see('已連上中繼站');
  for (const x of [t, o]) x.problems = x.problems.filter(p => !/WebSocket connection|ERR_/.test(p));
  o.clean();
});

await test('設定電腦：還沒設定時、電腦打不開 Twitch、只想在電腦上看畫面', async () => {
  const f = await stage('user', { name: 'erin', nick: '小朵', region: 'cn', mode: 'obs' }), t = await Tab.open({ cookie: f.cookie });
  await t.goto(`${LIVE}/#help`);
  await t.click('要，但電腦打不開 Twitch', '.pick label');
  await t.see('OBS 會把畫面送回中繼站');
  await t.tab('直播');
  await t.see('還沒有設定電腦');
  await t.shot('live-nopc');
  await t.click('設定 OBS');
  await t.see('在電腦的 OBS 匯入場景');                                  // 直播方式是 OBS 自己送到 Twitch，就看那一種的步驟
  await t.see('請改選「要，但電腦打不開 Twitch」');
  await t.tab('直播');
  await t.click('只用手機');
  await t.see('過幾秒觀眾就能看到');
  await stage('phone', { who: f.who });
  await t.see('直播順暢', 20_000);

  await t.tab('功能');
  await t.see('28°C');                                                 // 功能都列出來了，下面的位置才不會再動
  await t.click('電腦的 OBS', 'label');
  await t.see('沒有手機的畫面');                                        // 這裡的網址常被當成手機的畫面，貼到媒體來源
  await t.shot('feat-obs');
  await t.click('設定 OBS');
  await t.click('產生觀看網址');                                        // 直播中也可以
  const url = await t.until('觀看網址', "() => ([...document.querySelectorAll('.copyable code')].find(c => c.textContent.startsWith('srt://')) || {}).textContent", []);
  assert.ok(url.includes('?streamid=read:live/'), url.split('?')[0]);
  const { mode, air } = await stage('channel', { who: f.who });
  assert.deepEqual([mode, air], ['relay', 'on']);
  await t.shot('help-watch');
  assert.deepEqual(await audit(t, '在電腦上看畫面'), []);
  await t.tab('設定');
  await t.see('看畫面的電腦');                                          // 之後可以在這裡移除
  t.clean();
});

await test('電腦打不開 Twitch：設定、試播、直播、電腦斷線、改用手機、改回電腦', async () => {
  const f = await stage('user', { name: 'fay', nick: '小菲', region: 'cn', tried: false }), t = await Tab.open({ cookie: f.cookie, width: 1280, height: 900 }), found = [];
  const look = async name => { found.push(...await audit(t, name)); await t.size(390, 844); await t.shot(name); await t.size(1280, 900); };
  await stage('phone', { who: f.who });
  await t.goto(`${LIVE}/#help`);
  await t.click('要，但電腦打不開 Twitch', '.pick label');
  await t.see('先完成上一步，網址就會出現在這裡');
  await t.click('產生電腦設定');
  await t.see('這個網址只會顯示一次');
  const agent = await given(t, 1), push = await given(t, 3);
  assert.match(push, /^srt:\/\/[^?]+\?streamid=publish:prog\/[^&]+&passphrase=[^&]+&latency=2000000$/);
  await look('help-via');
  let o = await Tab.open({ width: 800, height: 600, inject: OBS });
  await o.goto(agent);
  await o.see('已連上中繼站');
  await t.click('開始試播');
  await t.see('請到電腦的 OBS 按「開始串流」');
  await o.run('() => obsstudio.startStreaming()');                     // 人在電腦前面按的
  await t.see('測試中，還需要', 20_000);                                  // 線路要看滿一分鐘才知道好不好，不過已經可以完成了
  await t.until('可以完成試播', "() => [...document.querySelectorAll('.steps .btn')].some(b => b.textContent === '完成試播' && !b.disabled)", [], 20_000);
  await look('help-via-trial');
  await t.click('完成試播');
  await o.until('試播完，OBS 停下來', '() => !fake.streaming');
  await t.see('手機和 OBS 都連上了');

  await t.click('開始直播');                                           // 在網站上按，OBS 就自己開始串流
  await t.see('正在等電腦的 OBS 送來畫面');
  await t.see('直播順暢', 30_000);
  assert.deepEqual(await fake(o, 'f => [f.streaming, f.scene]'), [true, '實況']);
  assert.deepEqual(await t.run("() => [...document.querySelectorAll('.sign .route b')].map(e => e.textContent)"), ['手機', '中繼站', 'OBS', '中繼站', 'Twitch']);
  await t.see('畫面大約比現場晚 11 秒。');                              // 手機 3 秒、電腦來回各 2 秒、Twitch 大約 4 秒
  await look('live-via');
  await t.click('暫離');
  await o.until('切到暫離', "() => fake.scene === '暫離'");
  await t.click('我回來了');
  await t.see('直播順暢');

  await stage('alone', { who: f.who });                                // 只有控制頁不見了：直播沒事，但是要說，手機斷線時不會切場景
  await o.close();
  await sign(t, '控制頁沒有連上');
  await t.see('直播正常，觀眾看到的是你在 OBS 選擇的畫面');
  await t.see('畫面大約比現場晚 11 秒。');
  assert.deepEqual(await t.run("() => [...document.querySelectorAll('.acts .btn')].map(b => b.textContent)"), ['暫離', '修復步驟', '結束直播']);
  await look('live-via-blind');
  await t.click('暫離');                                               // 觀眾看到的是中繼站的圖片，不是 OBS 的「暫離」場景：要說清楚
  await sign(t, '暫離中');
  await t.see('控制頁沒有連上，所以 OBS 沒有切換到「暫離」的場景');
  await t.see('你暫時離開。OBS 沒有切換場景：控制頁沒有連上');
  await look('live-via-away');
  await t.click('我回來了');
  o = await Tab.open({ width: 800, height: 600, inject: `${OBS}; Object.assign(fake, { streaming: true, scene: '實況' });` });
  await o.goto(agent);
  await stage('alone', { who: f.who, on: false });
  await sign(t, '直播順暢');

  const since = (await stage('channel', { who: f.who })).air_at, starts = () => fake(o, 'f => f.did.filter(x => x === "start").length'), n = await starts();
  await o.run('() => { fake.slow = true; fake.quit(); }');              // OBS 自己停了，不是人按的。叫它重新開始，它連了很久
  await o.until('中繼站叫 OBS 再開始', 'n => fake.did.filter(x => x === "start").length === n', [n + 1]);
  await sign(t, 'OBS 斷線');
  await t.click('重新開始串流');                                        // 人等不及，又按了一次
  await t.see('OBS 沒有開始串流', 20_000);
  assert.equal(await starts(), n + 1, '還在開始的時候，不能再叫 OBS 開始一次');
  await o.run('() => fake.go()');
  await t.see('直播順暢', 20_000);
  await o.run('() => { fake.slow = false; fake.late = true; fake.quit(); }');               // OBS 很忙，「停止了」晚了很久才說
  await t.see('OBS 已停止串流', 20_000);
  await o.run("() => { fake.late = false; dispatchEvent(new CustomEvent('obsStreamingStopped')); }");
  await t.see('直播順暢', 20_000);
  assert.deepEqual([(await stage('channel', { who: f.who })).air_at, await starts()], [since, n + 2], '還是同一場直播');

  await stage('computer', { who: f.who, sends: false });               // 電腦的網路壞了
  await sign(t, 'OBS 斷線');
  assert.deepEqual(await t.run("() => [...document.querySelectorAll('.acts .btn')].map(b => b.textContent)"), ['改用手機直播', '重新開始串流', '結束直播']);
  await look('live-noprog');
  await o.run('() => { fake.deaf = true; }');                          // 叫 OBS 先停再開始。它停了，卻沒有理會「開始」
  await t.click('重新開始串流');
  await t.see('OBS 沒有開始串流', 20_000);
  await o.run('() => { fake.deaf = false; }');
  await o.until('中繼站自己再叫一次', '() => fake.streaming', [], 40_000);
  assert.equal((await stage('channel', { who: f.who })).air_at, since, '停是中繼站叫的，不能當成有人按了停止');
  await sign(t, 'OBS 斷線');
  await t.click('改用手機直播');
  await t.see('要改用手機直播嗎？');
  await t.click('改用手機直播');
  await t.see('這一場由中繼站直接送到 Twitch', 20_000);
  assert.deepEqual([(await stage('channel', { who: f.who })).mode, (await stage('channel', { who: f.who })).air], ['relay', 'on']);
  await stage('computer', { who: f.who, sends: true });
  await look('live-back');
  await t.click('改回電腦的 OBS');
  await t.gone('這一場由中繼站直接送到 Twitch', 20_000);
  await t.see('直播順暢', 20_000);
  assert.equal((await stage('channel', { who: f.who })).mode, 'via');

  await stage('drops', { who: f.who, times: 5 });                      // 電腦的網路一直斷了又好。就算現在是通的，也要隨時可以改用手機
  await sign(t, 'OBS 一直斷線');
  await t.see('電腦和中繼站之間的連線斷了 5 次');
  assert.deepEqual(await t.run("() => [...document.querySelectorAll('.acts .btn')].map(b => b.textContent)"), ['暫離', '改用手機直播', '結束直播']);
  await look('live-drops');
  const a = await Tab.open({ width: 1280, height: 900 });               // 管理頁也看得到：有人來問的時候，才知道是他那邊的網路
  await a.goto(`${ADMIN}/`);
  await a.see('直播中，電腦的網路不穩');
  await a.see('最近 10 分鐘，OBS 斷線 5 次');
  await a.shot('admin-drops');
  a.clean();
  await t.click('改用手機直播');
  await t.see('要改用手機直播嗎？');
  await t.click('改用手機直播');
  await t.see('這一場由中繼站直接送到 Twitch', 20_000);
  await t.click('改回電腦的 OBS');                                     // 人說電腦好了，次數就從頭算
  await t.gone('這一場由中繼站直接送到 Twitch', 20_000);
  await sign(t, '直播順暢');
  assert.equal((await stage('channel', { who: f.who })).mode, 'via');
  await t.click('結束直播');
  await t.see('要結束直播嗎？');
  await t.click('結束直播');
  await o.until('OBS 也停了', '() => !fake.streaming');
  await t.see('手機和 OBS 都連上了');
  for (let i = 0; (await stage('channel', { who: f.who })).hold; i++) {          // 真的停了，下一次在電腦上按開始才會自動開播
    assert.ok(i < 40, '停了 10 秒，還是不能自動開播');
    await new Promise(done => setTimeout(done, 250));
  }
  await o.run('() => obsstudio.startStreaming()');                     // 人在電腦前面，自己按開始，再按停止
  await t.see('直播順暢', 30_000);
  await o.run('() => obsstudio.stopStreaming()');
  await t.see('手機和 OBS 都連上了');

  await t.tab('設定');
  await t.see('電腦的 OBS 開始串流後，自動開始直播');
  await t.see('手機斷線或暫離時，看到的是 OBS 的場景');
  await t.click('只用手機', 'label');
  await t.see('手機連上後自動開始直播');
  t.clean();
  o.clean();
  assert.deepEqual(found, []);
});

await test('管理頁', async () => {
  const f = await stage('user', { name: 'carol', nick: '<i>小安</i>' }), t = await Tab.open({ width: 1280, height: 900 });
  await t.goto(`${ADMIN}/`);
  await t.see('<i>小安</i>');
  await t.see('目前只有一台主機');
  await t.see('/ 100 Mbps');                                           // 線路的速度，不是防火牆給使用者的上限
  await t.see('所有使用者合計最多 42 Mbps');
  assert.match(await t.run("() => document.getElementById('version').textContent"), /^v\d+\.\d+\.\d+$/);
  await t.click('邀請使用者');
  await t.fill('暱稱', '太長的暱稱'.repeat(6));                       // 伺服器只收 24 個字，所以欄位也只能輸入這麼多，不能按了才說太長
  assert.equal(await t.run("() => document.querySelector('dialog input').value.length"), 24);
  await t.fill('暱稱', '新使用者');
  await t.click('產生邀請連結');
  const url = await t.until('連結', "() => (document.querySelector('dialog .url') || {}).textContent", []);
  assert.ok(url.startsWith(`${LIVE}/i#`));
  await t.click('關閉');
  await t.see('等待接受邀請');
  const manage = async (who, what) => {
    await t.press(`${who} 的管理`, "who => [...document.querySelectorAll('#users tr')].find(r => r.textContent.startsWith(who)).querySelector('button')", [who]);
    await t.click(what, 'dialog .item');
  };
  await manage('<i>小安</i>', '流量上限');
  await t.fill('上限（GB）', '5000');
  await t.click('儲存');
  await t.see('/ 5,000 GB');
  await manage('<i>小安</i>', '重設密碼');
  await t.click('產生連結');
  assert.ok((await t.until('連結', "() => (document.querySelector('dialog .url') || {}).textContent", [])).startsWith(`${LIVE}/r#`));
  await t.click('關閉');
  await t.click('暫停所有直播');
  await t.click('暫停所有直播');
  await t.see('目前暫停所有人的直播');
  await t.click('恢復所有直播');
  await t.gone('目前暫停所有人的直播');
  await manage('<i>小安</i>', '停用帳號');
  await t.click('停用', 'dialog button.risk');
  await t.see('已停用');
  assert.ok(!(await t.run('() => document.documentElement.outerHTML')).includes(f.phone.srt.streamid.split(':').pop()));
  await t.shot('admin');
  assert.deepEqual(await audit(t, '管理頁'), []);
  await t.size(390, 844);
  await t.shot('admin-phone');
  await t.size(1280, 900);
  // 編號是第幾位：刪掉一個人，後面的往前補，新來的接在最後，中間不會跳號
  const names = async () => (await t.run("() => [...document.querySelectorAll('#users tr')].map(r => r.firstChild.textContent)")).map(x => x.split(' #')), before = await names(), at = before.findIndex(([x]) => x === '<i>小安</i>');
  assert.deepEqual(before.map(([, n]) => Number(n)), before.map((_, i) => i + 1));
  assert.equal(before[at + 1][0], '新使用者');
  await manage('<i>小安</i>', '刪除帳號');
  await t.click('取消', 'dialog button');
  assert.equal((await names()).length, before.length);                  // 會先問，按了取消就什麼都沒發生
  await manage('<i>小安</i>', '刪除帳號');
  await t.click('刪除', 'dialog button.risk');
  await t.until('刪掉了', "() => !document.querySelector('#users').textContent.includes('小安')");
  await stage('user', { name: 'cody', nick: '補上來的人' });
  await t.see('補上來的人');
  const after = await names();
  assert.deepEqual([after.map(([, n]) => Number(n)), after[at][0], after.at(-1)[0]], [before.map((_, i) => i + 1), '新使用者', '補上來的人']);

  // 註冊不限制人數：人很多的時候，只列出最近用過的，並說還有別人
  await stage('crowd', { n: 230 });
  await t.see('只有註冊、還不能直播的人（230）');
  await t.click('只有註冊、還不能直播的人（230）');
  await t.see('這裡只列出最近使用過的 200 位');
  assert.deepEqual(await t.run("() => [document.querySelectorAll('#guests tr').length, document.querySelector('#guests tr').textContent.includes('crowd229')]"), [200, true]);
  assert.deepEqual(await audit(t, '管理頁，註冊的人很多'), []);
  await stage('crowd', { n: 3 });
  await t.see('只有註冊、還不能直播的人（3）');
  await t.gone('這裡只列出最近使用過的');
  await stage('crowd', { n: 0 });
  await t.gone('只有註冊、還不能直播的人');
  t.clean();

  // Cloudflare Access 的登入過期了，會把每個請求轉到它的登入頁。要說清楚，剛才的資料留著，按一下就能重新登入
  await t.meet(`${ADMIN}/api/*`, id => t.give(id, 302, { Location: 'https://access.irl.test/login' }));
  await t.see('登入已經過期，所以下面的資料停在剛才的樣子。請重新登入');
  await t.see('目前只有一台主機');
  assert.deepEqual(await audit(t, '管理頁，登入過期'), []);
  await t.send('Fetch.disable');
  await t.click('重新登入');
  await t.until('重新登入之後', `() => { const x = document.body.innerText; return x.includes('目前只有一台主機') && !x.includes('登入已經過期'); }`);
});

await test('懶人包：Android 的三個 App', async () => {
  const f = await stage('user', { name: 'andy', nick: '小安卓', tried: true }), t = await Tab.open({ cookie: f.cookie });
  const asked = () => t.run("() => [...document.querySelectorAll('.pickers fieldset')].filter(f => f.checkVisibility()).map(f => f.querySelector('legend').textContent)");
  const store = () => t.run("() => document.querySelector('.steps a[target=_blank]').href");
  await t.goto(`${LIVE}/#live`);
  await t.see('到 Moblin 按「開實況」');
  await t.tab('懶人包');
  await t.see('安裝 Moblin');
  assert.deepEqual(await asked(), ['要用電腦的 OBS 嗎？', '手機', '相機']);
  assert.equal(await store(), 'https://apps.apple.com/app/id6466745933');

  await t.click('Android', '.pick label');
  await t.see('安裝 IRLwhatever');
  assert.deepEqual(await asked(), ['要用電腦的 OBS 嗎？', '手機', '相機', '直播 App']);
  await t.click('更多選項');
  assert.deepEqual(await asked(), ['要用電腦的 OBS 嗎？', '手機', '相機', '直播 App', '網路模式', '延遲目標', '影格率（FPS）']);
  assert.ok((await store()).endsWith('?id=com.irlwhatever.app'));
  assert.equal(await chosen(t), '只用手機 · Android · IRLwhatever · 30 FPS · H.264');
  assert.deepEqual(await kept(t, '影格率（FPS）'), KEPT);
  await t.click('產生手機設定');
  const one = await link(t, 'irlwhatever://settings?');
  assert.ok(one.includes('destination=srt%3A%2F%2F'));
  await t.see('打開 IRLwhatever');
  await t.shot('help-android-iw');

  const by = () => t.run("() => document.querySelector('.route .leg em').textContent"), two = `srtla%3A%2F%2F${one.match(/%2F%2F(\w+)/)[1]}.in.irl.test%3A8892`;
  await t.click('IRL Pro', '.pick label');
  await t.see('安裝 IRL Pro');
  assert.equal(await by(), 'SRT');
  await t.click('雙網聚合', '.pick label');                          // Android 只有 IRLwhatever 能同時用兩個網路：不再問用哪一個，直接換成它的步驟，也說為什麼
  await t.see('安裝 IRLwhatever');
  await t.see('Android 只有 IRLwhatever 能同時用兩個網路');
  await t.see('讓手機同時連上兩個網路');                                 // 同一把碼，只有連到哪裡不一樣，所以不用重新產生
  assert.deepEqual([await by(), await asked()], ['SRTLA', ['要用電腦的 OBS 嗎？', '手機', '相機', '網路模式', '延遲目標', '影格率（FPS）']]);
  assert.equal(await link(t, 'irlwhatever://settings?'), one.replace(/srt%3A%2F%2F.*?%3A8891/, two));
  await t.click('不用匯入，自己填寫設定');
  assert.ok((await given(t)).startsWith('srtla://'));
  await t.shot('help-android-two');
  assert.deepEqual(await audit(t, '兩個網路'), []);
  await t.size(390, 844);

  await t.click('單網路', '.pick label');                                // 改回一個，就回到原本選的 App
  await t.see('安裝 IRL Pro');
  await t.gone('讓手機同時連上兩個網路');
  await t.gone('Android 只有 IRLwhatever 能同時用兩個網路，');
  assert.deepEqual([await by(), (await asked()).slice(-4)], ['SRT', ['直播 App', '網路模式', '延遲目標', '影格率（FPS）']]);
  assert.ok((await store()).endsWith('?id=app.irlpro.android'));
  const pro = await link(t, 'larix://set/v1/?');
  assert.ok(pro.includes('=srt%3A%2F%2F') && pro.includes('enc[vid][format]=avc') && pro.includes('enc[vid][adaptiveBitrate]=4'), pro.split('&').filter(x => x.startsWith('enc')).join('&'));
  await t.see('打開 IRL Pro');
  await t.see('Import settings');
  await t.see('把 Bitrate mode 改成 Constant bitrate');
  assert.equal(scan(await t.shot('qr-android', await box(t, 'svg.qr'))), pro);
  await t.click('不用匯入，自己填寫設定');
  assert.ok((await given(t)).startsWith('srt://'));
  await t.shot('help-android');
  assert.deepEqual(await audit(t, 'Android'), []);
  await t.size(390, 844);

  await t.click('Larix', '.pick label');                               // 換一個 App 不用重新產生，同一份設定換成那個 App 的連結
  await t.see('滿 1 小時就會停止');
  assert.equal(await by(), 'SRT');
  assert.ok((await link(t, 'larix://set/v1/?')).includes('enc[vid][adaptiveBitrate]=3'));
  assert.ok((await link(t, 'larix://set/v1/?')).includes('=srt%3A%2F%2F'));
  assert.ok((await store()).startsWith('https://softvelum.com/'));
  await t.shot('help-android-larix');
  await t.click('DJI Pocket', '.pick label');                          // 要接相機就只剩一個能用，不再問用哪一個
  await t.see('安裝 IRLwhatever');
  assert.deepEqual(await asked(), ['要用電腦的 OBS 嗎？', '手機', '相機', '網路模式', '延遲目標', '影格率（FPS）']);
  await t.click('雙網聚合', '.pick label');
  assert.ok((await link(t, 'irlwhatever://settings?')).includes(two));
  await t.see('如果相機連的是手機的熱點');
  await t.shot('help-dji-two');
  assert.equal(await chosen(t), '只用手機 · Android · IRLwhatever · DJI · 雙網聚合 · 30 FPS · H.264');
  await t.click('單網路', '.pick label');
  await t.gone('讓手機同時連上兩個網路');
  assert.ok((await link(t, 'irlwhatever://settings?')).includes('destination=srt%3A%2F%2F'));

  await t.click('iPhone', '.pick label');
  await t.click('雙網聚合', '.pick label');
  await t.see('Moblin 會自動把畫面分給兩個網路傳送');
  assert.ok((await link(t, 'moblin://?')).includes('srtla%3A%2F%2F'));
  await t.click('Android', '.pick label');

  await t.tab('直播');                                                 // 直播頁的說明也換成 Android 的說法，重新打開也記得
  await t.see('到直播 App 按下開始');
  await t.goto(`${LIVE}/?again#live`);
  await t.see('到直播 App 按下開始');
  t.clean();
});

await test('懶人包：60 FPS 和 H.265', async () => {
  const f = await stage('user', { name: 'finn', nick: '小風' }), t = await Tab.open({ cookie: f.cookie, width: 1280, height: 900 }), format = "() => [...document.querySelectorAll('legend')].some(e => e.textContent === '影像格式' && e.checkVisibility())";
  const video = async () => { const v = JSON.parse(decodeURIComponent((await link(t, 'moblin://?')).slice('moblin://?'.length))).streams[0].video; return [v.codec, v.fps, v.bitrate]; };
  await t.goto(`${LIVE}/#help`);
  await t.click('產生手機設定');
  assert.deepEqual(await video(), ['H.264/AVC', 30, 5_000_000]);
  await t.see('大約會使用 2.3 GB');
  await t.click('更多選項');
  await t.click('60', '.pick label');                                  // 不用重新產生，同一份設定換成新的畫質
  await t.see('每秒 60 格的動作比較順');
  await t.see('大約會使用 2.8 GB');
  assert.deepEqual([await video(), await t.run(format)], [['H.264/AVC', 60, 6_000_000], false]);              // 只用手機：直接送到 Twitch，只能是 H.264

  await t.click('要，但電腦打不開 Twitch', '.pick label');
  await t.click('H.265（HEVC）', '.pick label');
  await t.see('Twitch 只收 H.264，所以會由電腦的 OBS 重新編碼');
  for (const words of ['「位元率」填 6000', 'FPS 選擇 60', '每小時大約會使用 4.7 GB', '大約會使用 1.9 GB']) await t.see(words);
  assert.deepEqual([await video(), await chosen(t)], [['H.265/HEVC', 60, 4_200_000], 'OBS 經中繼站 · iPhone · 60 FPS · H.265']);
  await t.size(1280, 600);                                             // 筆記型電腦：左邊放不下，自己能捲
  assert.deepEqual(await kept(t, '影像格式'), KEPT);
  const found = await audit(t, '60 FPS 和 H.265');
  await t.size(1280, 900);
  await t.shot('help-quality-1280');
  await t.click('要，用電腦的 OBS', '.pick label');
  await t.see('讓 OBS 也用每秒 60 格');
  await t.size(390, 844);
  await t.shot('help-quality-390');
  await t.goto(`${LIVE}/?again#help`);
  await t.see('讓 OBS 也用每秒 60 格');                                 // 記得上次選的，而且看得到選了什麼
  assert.ok(await t.run("() => document.querySelector('.pickers details').open"));
  await t.click('不用，只用手機', '.pick label');
  await t.click('產生手機設定');
  assert.deepEqual([await video(), await chosen(t)], [['H.264/AVC', 60, 6_000_000], '只用手機 · iPhone · 60 FPS · H.264']);
  await t.click('常見問題', '.lead button');
  await t.until('捲到常見問題', "() => { const y = document.querySelector('.faq').getBoundingClientRect().top; return y > 40 && y < innerHeight / 2; }");      // 沒有被最上面的頁籤蓋住
  assert.deepEqual(found, []);
  t.clean();
});

await test('懶人包：讓使用者自己選延遲', async () => {
  const f = await stage('user', { name: 'hugo', nick: '小雨', region: 'cn' }), t = await Tab.open({ cookie: f.cookie, width: 1280, height: 900 });
  const phone = async () => { const s = JSON.parse(decodeURIComponent((await link(t, 'moblin://?')).slice('moblin://?'.length))).streams[0]; return [s.srt.latency, new URL(s.url).protocol]; };
  const seconds = () => t.run("() => [...[...document.querySelectorAll('fieldset')].find(e => e.textContent.startsWith('延遲目標')).querySelectorAll('label')].filter(l => l.checkVisibility()).map(l => l.textContent + (l.querySelector('input').checked ? '＊' : ''))");
  const pc = () => t.run("() => [...document.querySelectorAll('.copyable code')].map(c => (c.textContent.match(/^srt:.*latency=(\\d+)$/) || [])[1]).filter(Boolean)");
  await t.goto(`${LIVE}/#help`);
  await t.click('產生手機設定');
  assert.deepEqual(await phone(), [3000, 'srt:']);
  await t.click('更多選項');
  assert.deepEqual(await seconds(), ['1 秒', '2 秒', '3 秒（建議）＊']);
  await t.click('1 秒', '.pick label');                                 // 不用重新產生，同一份設定換成新的延遲
  await t.see('延遲越低，觀眾越快看到你的反應');
  assert.deepEqual(await phone(), [1000, 'srt:']);
  await t.click('雙網聚合', '.pick label');                              // 兩個網路要排好順序，不能只有 1 秒
  await t.see('所以延遲最低只能選 2 秒');
  assert.deepEqual([await seconds(), await phone(), await chosen(t)], [['2 秒＊', '3 秒（建議）'], [2000, 'srtla:'], '只用手機 · iPhone · 雙網聚合 · 延遲 2 秒 · 30 FPS · H.264']);
  await t.click('單網路', '.pick label');
  await t.click('要，但電腦打不開 Twitch', '.pick label');
  await t.see('手機和電腦的設定都要重新產生並匯入');
  await t.click('產生電腦設定');
  await t.click('已經有自己的場景，或不想用場景檔');
  assert.deepEqual(await pc(), ['1500000', '1500000']);
  await t.click('1 秒', '.pick label');
  await t.click('已經有自己的場景，或不想用場景檔');
  assert.deepEqual([await pc(), await phone()], [['1000000', '1000000'], [1000, 'srt:']]);
  const found = await audit(t, '延遲');
  await t.size(1280, 900);
  await t.shot('help-delay-1280');
  await t.goto(`${LIVE}/?again#help`);                                  // 記得上次選的
  await t.see('延遲越低，觀眾越快看到你的反應');
  assert.deepEqual(await seconds(), ['1 秒＊', '2 秒', '3 秒（建議）']);
  assert.deepEqual(found, []);
  t.clean();
});

await test('功能頁：一邊開關，一邊看得到預覽', async () => {
  const f = await stage('user', { name: 'nora', nick: '小諾' }), t = await Tab.open({ cookie: f.cookie });
  await t.goto(`${LIVE}/#feat`);
  await t.see('28°C');
  await t.turnOn('文字');
  // 從頭捲到尾，預覽不能蓋到任何按得到的東西。寬的時候，捲到每一個開關都還看得到它；手機上不固定，跟著頁面捲走
  const looks = wide => t.run(`async wide => {
    const bad = new Set(), prev = document.querySelector('.prev'), bar = document.querySelector('.bar'), drawn = () => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    const all = [...document.querySelectorAll('.feat .sw')], press = [...document.querySelectorAll('.feats :is(.sw, button, a, summary, select, input)')];
    for (let y = 0; y < document.documentElement.scrollHeight; y += 150) {
      scrollTo({ top: y, behavior: 'instant' });
      await drawn();
      const p = prev.getBoundingClientRect();
      for (const e of press) {
        const b = e.getBoundingClientRect();
        if (b.width && p.left < b.right - 1 && b.left < p.right - 1 && p.top < b.bottom - 1 && b.top < p.bottom - 1) bad.add('蓋住「' + (e.closest('li')?.dataset.name || e.textContent.trim().slice(0, 12)) + '」');
      }
    }
    const space = document.querySelector('.feats .side').getBoundingClientRect().top - document.querySelector('.flist').getBoundingClientRect().bottom;
    if (space < 0 || space > 30) bad.add('清單和下面的卡片差 ' + Math.round(space) + ' px');
    for (const s of wide ? all : []) {
      s.scrollIntoView({ block: 'center', behavior: 'instant' });
      await drawn();
      const p = prev.getBoundingClientRect(), top = Math.max(0, bar.getBoundingClientRect().bottom);
      if (p.top < top - 1 || p.bottom - innerHeight > (innerHeight < 500 ? p.height / 4 : 0)) bad.add(s.closest('li').dataset.name + '：看不到預覽');
    }
    return all.length < 8 || press.length < 14 ? ['開關 ' + all.length + ' 個，按得到的 ' + press.length + ' 個'] : [...bad];
  }`, wide);
  for (const [w, h] of [[1640, 984], [1280, 900], [768, 1024], [844, 390], [600, 800], [390, 844], [360, 640]]) {
    await t.size(w, h);
    await sleep(200);
    assert.deepEqual(await looks(w >= 700), [], `${w} × ${h}`);
  }
  await t.size(1280, 700);
  await t.run("() => scrollTo({ top: 0, behavior: 'instant' })");
  await t.turnOn('速度和里程');
  await t.click('連接手機定位');                                         // 提醒裡的按鈕：捲到定位的卡片，不能被固定的頁籤蓋住
  await t.see('OwnTracks 會詢問是否套用設定');
  await sleep(900);
  const [card, bar] = await t.run("() => ['.side section', '.bar'].map(c => document.querySelector(c).getBoundingClientRect()).map(r => [r.top, r.bottom])");
  assert.ok(card[0] >= bar[1] - 1 && card[0] < 500, `卡片從 ${card[0]} 開始，頁籤到 ${bar[1]}`);
  t.clean();
});

await test('換頁和換語言：畫面不空白、不左右晃，內容一次到齊', async () => {
  const f = await stage('user', { name: 'kira', nick: '小奇', tried: true, mode: 'via', region: 'cn' }), slow = { offline: false, latency: 120, downloadThroughput: -1, uploadThroughput: -1 };
  const open = async cookie => { const x = await Tab.open({ cookie, width: 1280, height: 900, bars: true, inject: `${FRAMES};${remember('tw')}` }); await x.send('Network.emulateNetworkConditions', slow); return x; };
  const t = await open(f.cookie);
  await stage('history', { who: f.who });
  await t.goto(`${LIVE}/#live`);
  await t.until('直播頁', "() => document.querySelector('.sign')");
  await t.shot('swap');                                                // 先拍一張：沒有人在看的瀏覽器，拍過之後才會一直重畫
  await t.until('天氣拿到了', "() => fetch('/api/me/features').then(r => r.json()).then(d => d.items.some(i => i.name === 'weather'))");      // 後端要另外去問，剛登入的前幾秒還沒有
  await t.until('拍照的時候收起來的捲軸回來了', `() => { const at = Math.round(document.querySelector('#tabs button').getBoundingClientRect().left * 10) / 10;
    return innerWidth > document.documentElement.clientWidth && seen.length > 10 && seen.slice(-10).every(x => x.left === at); }`);
  /** 做一件會換畫面的事，回傳那段時間的每一格。same：換過去之後，字數不會再變。 */
  const watch = async (what, does, same = true) => {
    const was = await t.run('() => { seen.splice(0, seen.length - 1); return seen[0].n; }');
    await does();
    await t.until(`${what}：換過去之後，再錄 30 格`, 'n => seen.filter(x => x.n > n).length > 30', [was]);      // 忙的時候一秒只有幾格，所以數格數，不只看時間
    await sleep(900);
    const all = await t.run('() => seen'), fresh = all.filter(x => x.n > was);
    assert.equal(all.filter(x => x.words < 5).length, 0, `${what}：中間有空白的畫面`);
    assert.deepEqual([...new Set(all.map(x => x.left))].length, 1, `${what}：頁籤左右晃 ${[...new Set(all.map(x => x.left))]}`);
    if (same) assert.deepEqual([...new Set(fresh.map(x => `${x.n} ${x.words}`))].length, 1, `${what}：分好幾次才出現 ${JSON.stringify([...new Set(fresh.map(x => `第 ${x.n} 次，${x.words} 字`))])}`);
    return all;
  };
  const language = () => t.press('換語言', "() => document.getElementById('lang')", []);
  for (const name of ['功能', '懶人包', '設定', '直播', '功能', '設定']) await watch(`換到「${name}」`, () => t.tab(name), name !== '直播');
  await watch('換成簡體', language);
  await t.see('已连接的设备');
  await watch('換回繁體', language);

  // 改設定會重畫這一頁：停在原本捲到的地方。換到別頁才回到開頭，而且頁籤不會從滑鼠底下跳開
  const jump = y => t.run("y => { scrollTo({ top: y, behavior: 'instant' }); return scrollY; }", y), down = await jump(260);
  assert.equal(down, 260);
  await sleep(100);
  const saved = await watch('改直播方式', () => t.run("() => document.querySelector('.set .cards input:not(:checked)').click()"));
  assert.deepEqual([...new Set(saved.map(x => x.top))], [down], '改了設定，畫面卻跳到別的地方');
  await watch('捲下去之後換頁', () => t.run("() => [...document.querySelectorAll('#tabs button')].find(b => b.textContent === '懶人包').click()"));
  assert.equal(await t.run("() => scrollY - document.getElementById('tabs').offsetTop"), 0);

  // 資料很慢：不會一直停在舊的那一頁，先換過去，資料到了再補上
  let free;
  const held = new Promise(ok => { free = ok; }), keys = "() => document.querySelectorAll('.keys li').length";
  await t.meet(`${LIVE}/api/me/keys`, id => held.then(() => t.send('Fetch.continueRequest', { requestId: id })));
  await t.tab('設定');
  await t.see('斷線多久後結束直播', 5000);
  assert.equal(await t.run(keys), 0);
  free();
  await t.until('補上裝置', keys);
  t.clean();

  // 首頁：一次出現，也只問一次「我是誰」
  const o = await open('');
  await o.goto(`${LIVE}/`);
  await o.see('帳號或 Email');
  await o.until('首頁出現之後，再錄 30 格', '() => seen.filter(x => x.words).length > 30');
  await sleep(600);
  const all = (await o.run('() => seen')).map(x => x.words), words = [...new Set(all)].filter(Boolean);
  assert.equal(all[0], 0, '要從空白的時候就開始錄');
  assert.equal(words.length, 1, `首頁分成 ${words.length} 次才到齊：${words}`);
  assert.equal(o.replies.filter(([, url]) => url === `${LIVE}/api/me`).length, 1);
  o.clean();
});

await test('懶人包左邊的選項：電腦上一眼看得完，選了哪個一看就知道', async () => {
  const f = await stage('user', { name: 'wade', nick: '阿峰', tried: true, mode: 'via', region: 'cn' });
  for (const [dark, enough] of [[true, 1.5], [false, 1.2]]) {
    const t = await Tab.open({ cookie: f.cookie, dark, width: 2048, height: 984, bars: true });          // 2560 × 1440 的螢幕、放大到 125%
    await t.goto(`${LIVE}/#help`);
    await t.click('要，但電腦打不開 Twitch', '.pick label');
    await t.click('更多選項');
    await t.until('更多選項', "() => document.querySelector('.pickers details').open");
    const [need, has, rows, clear] = await t.run(`() => {
      const p = document.querySelector('.pickers'), lum = c => { const [r, g, b] = c.match(/[\\d.]+/g).map(v => { v /= 255; return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; }); return .2126 * r + .7152 * g + .0722 * b; };
      const card = lum(getComputedStyle(p).backgroundColor), light = [...p.querySelectorAll('.pick input:checked + span')].map(e => { const x = lum(getComputedStyle(e).backgroundColor); return (Math.max(x, card) + .05) / (Math.min(x, card) + .05); });
      return [p.scrollHeight, p.clientHeight, [...p.querySelectorAll('.seg')].map(s => new Set([...s.children].map(x => Math.round(x.getBoundingClientRect().top))).size), Math.min(...light)];
    }`);
    assert.ok(need <= has, `選項有 ${need} px 高，只看得到 ${has} px`);
    assert.deepEqual(rows, [1, 1, 1, 1, 1, 1], '手機、相機、網路、延遲、影格率、影像格式，都是一排');
    assert.ok(clear >= enough, `選到的那一格，跟卡片的明暗只差 ${clear.toFixed(2)} 倍`);
    t.clean();
  }
});

await test('切換語言：整個網站都換過去，不混在一起', async () => {
  const f = await stage('user', { name: 'lily', nick: 'Lily', tried: true, mode: 'via', region: 'cn' }), t = await Tab.open({ cookie: f.cookie, width: 1280, height: 900 }), wrong = [];
  await stage('history', { who: f.who });
  await t.goto(`${LIVE}/#help`);
  await t.click('產生手機設定');                                         // 裝置的名稱是當時的語言
  await link(t, 'moblin://?');                                          // 先等它做完：結果回來會重畫，下一顆會往下移，太快按就按空了
  await t.click('產生電腦設定');
  await t.until('電腦的設定', "() => document.querySelectorAll('.copyable code').length > 2");
  await t.tab('功能');
  await t.see('28°C');
  await t.inside('天氣', 'summary');
  await t.run("() => { const s = [...document.querySelectorAll('.feat select')].find(x => [...x.options].some(o => o.value === 'guangzhou')); s.value = 'guangzhou'; s.dispatchEvent(new Event('change')); }");
  await t.see('廣州 ');
  /** 按右上角的語言。按鈕上的字和整頁是一起換的。 */
  const turn = async (x, lang) => {
    await x.press('換語言', "() => [document.getElementById('lang')].find(b => b?.checkVisibility())", []);
    await x.until('換過去', "w => document.getElementById('lang').textContent === w", [lang === 'cn' ? '繁體' : '简体']);
    assert.equal(await x.run('() => document.documentElement.lang'), lang === 'cn' ? 'zh-Hans' : 'zh-Hant-TW');
  };
  const swap = async (lang, city) => {
    await turn(t, lang);
    assert.ok((await t.until('功能頁重畫', "() => { const x = document.querySelector('.prev')?.textContent; return x?.includes('28°C') && x; }")).includes(`${city} 28°C`), '城市的名稱要一起換，不能等下一次更新');
  };
  const read = async (lang, tabs) => {
    for (const name of tabs) {
      await t.tab(name);
      await t.until(name, "() => document.querySelector('#page').innerText.length > 80");
      await sleep(600);
      await t.run("() => document.querySelectorAll('details').forEach(d => { d.open = true; })");
      await sleep(100);
      const mixed = odd(lang, (await t.text()).replace(/简体|繁體|^手機$/gm, ''));       // 有一支裝置的名稱是「手機」：自己取的名稱照原樣顯示
      if (mixed) wrong.push(`${name}：${mixed}`);
    }
  };
  await swap('cn', '广州');
  await read('cn', ['直播', '懒人包', '设置']);
  for (const x of ['我的手机', '家里的电脑']) await t.see(x);
  await t.tab('功能');
  await t.until('功能頁', "() => document.querySelector('.prev')?.textContent.includes('28°C')");
  await read('cn', ['功能']);
  await swap('tw', '廣州');
  await read('tw', ['直播', '功能', '懶人包', '設定']);
  for (const x of ['我的手機', '家裡的電腦']) await t.see(x);
  const out = await Tab.open({ width: 1280, height: 900 });
  for (const path of ['/', '/join', '/forgot']) {
    await out.goto(LIVE + path);
    for (const lang of ['cn', 'tw']) {
      await turn(out, lang);
      await sleep(300);
      const mixed = odd(lang, (await out.text()).replace(/简体|繁體/g, ''));
      if (mixed) wrong.push(`${path}：${mixed}`);
    }
  }
  assert.deepEqual(wrong, []);
  for (const x of [t, out]) x.clean();
});

await test('版面：五種寬度、繁簡、深淺', async () => {
  const f = await stage('user', { name: 'dora', nick: '名字很長很長的使用者', tried: true }), found = [];
  await stage('phone', { who: f.who });
  await stage('history', { who: f.who });
  for (const [dark, lang] of [[false, 'tw'], [true, 'cn']]) {
    const t = await Tab.open({ cookie: f.cookie, dark, inject: remember(lang) }), tag = `${lang}${dark ? '-深色' : ''}`;
    for (const page of ['live', 'feat', 'help', 'set']) {
      await t.goto(`${LIVE}/?${lang}#${page}`);
      await t.until(page, "() => document.querySelector('#page').innerText.length > 80");
      await sleep(1200);
      if (page === 'feat' || page === 'help') await t.run("() => document.querySelectorAll('details').forEach(d => { d.open = true; })");
      found.push(...await audit(t, `${tag} ${page}`));
      await t.size(390, 844);
      await sleep(200);
      await t.shot(`${tag}-${page}-390`);
      await t.size(1280, 900);
      await sleep(200);
      await t.shot(`${tag}-${page}-1280`);
    }
    await t.goto(`${LIVE}/?obs#help`);
    await t.click(lang === 'tw' ? '要，用電腦的 OBS' : '要，用电脑的 OBS', '.pick label');
    await t.click(lang === 'tw' ? 'Android' : '安卓', '.pick label');
    await t.click('DJI Pocket', '.pick label');
    found.push(...await audit(t, `${tag} help obs`));
    await t.size(390, 844);
    await t.shot(`${tag}-help-obs-390`);
    await t.click(lang === 'tw' ? '要，但電腦打不開 Twitch' : '要，但电脑打不开 Twitch', '.pick label');         // 最長的路線：六站
    found.push(...await audit(t, `${tag} help via`));
    for (const w of [320, 390]) { await t.size(w, 844); await t.shot(`${tag}-help-via-${w}`); }
    t.clean();
    const login = await Tab.open({ dark, inject: remember(lang) });
    await login.goto(`${LIVE}/`);
    await login.until('登入頁', "() => Boolean(document.querySelector('form.enter'))");
    found.push(...await audit(login, `${tag} 首頁`, [250, 320, 390, 768, 1000, 1280]));
    for (const w of [390, 1280]) { await login.size(w, w > 400 ? 900 : 844); await sleep(200); await login.shot(`${tag}-front-${w}`); }
    await login.goto((await stage('invite', { nick: `客人${tag}` })).link);
    await login.until('邀請頁', "() => Boolean(document.querySelector('.enter .points'))");
    found.push(...await audit(login, `${tag} 邀請`));
    await login.size(390, 844);
    await login.shot(`${tag}-invite-390`);
    login.clean();
  }
  assert.deepEqual(found, []);
});

await test('更新之後，瀏覽器不會把新舊檔案混在一起用', async () => {
  const f = await stage('user', { name: 'gus', nick: '阿古' }), idle = await Tab.open({ cookie: f.cookie });
  const left = await Tab.open({ context: idle.context }), t = await Tab.open({ context: idle.context }), src = "() => document.querySelector('script[src]').src";
  const moved = (x, name, was) => x.until(`${name}換成新的`, "old => document.readyState === 'complete' && document.querySelector('script[src]').src !== old", [was], 20_000);
  await t.goto(`${LIVE}/`);
  await t.see('過幾秒觀眾就能看到');
  for (const [tab, words] of [['功能', '28°C'], ['設定', '已連接的裝置'], ['懶人包', '選好你要用的設備']]) { await t.tab(tab); await t.see(words); }      // 每一頁都打開過，檔案都存在瀏覽器裡了
  await t.click('產生手機設定');
  const setup = await link(t, 'moblin://?'), was = await t.run(src);
  await left.goto(`${LIVE}/#set`);
  await left.see('已連接的裝置');
  await idle.goto(`${LIVE}/`);
  await idle.see('過幾秒觀眾就能看到');

  const pc = await stage('user', { name: 'hank', nick: '阿漢' }), p = await Tab.open({ cookie: pc.cookie });
  await p.goto(`${LIVE}/#help`);
  await p.click('要，用電腦的 OBS', '.pick label');
  await p.click('產生電腦設定');
  const o = await Tab.open({ width: 800, height: 600, inject: OBS }), late = { context: o.context, width: 800, height: 600, inject: OBS }, brb = await Tab.open(late);
  await o.goto(await given(p, 1));
  await o.see('已連上中繼站');
  await o.until('在電腦裡存了一份', "async () => (await (await caches.open('obs')).keys()).length > 8");
  await brb.goto((await given(p, 2)).replace('/o#', '/o?only=brb#'));
  await brb.see('馬上回來');
  const old = [await o.run(src), await brb.run(src)];

  await stage('update');
  await moved(idle, '停在「直播」的頁面', was);
  await moved(o, 'OBS 的控制頁', old[0]);
  await moved(brb, 'OBS 的馬上回來', old[1]);
  await o.see('已連上中繼站');
  await brb.see('馬上回來');
  assert.deepEqual(await o.run("async () => [...new Set((await (await caches.open('obs')).keys()).map(r => new URL(r.url).pathname.split('/')).filter(x => x[1] === 's').map(x => x[2]))].length"), 1);      // 電腦裡只留新的那一份
  assert.deepEqual([await t.run(src), await link(t, 'moblin://?')], [was, setup]);         // 正在看只顯示一次的設定：不換，等他換頁
  await left.run("() => { import('/s/features.js'); }");                                   // 還沒看過的那一頁，檔案已經換掉了
  await moved(left, '要不到舊檔案的頁面', was);
  await left.see('已連接的裝置');
  await stage('phone', { who: f.who });
  await idle.see('直播很順', 20_000);
  await t.tab('設定');
  await moved(t, '換了頁的', was);
  await t.see('已連接的裝置');
  for (const [tab, words] of [['功能', '28°C'], ['懶人包', '選好你要用的設備'], ['直播', '直播很順']]) { await t.tab(tab); await t.see(words); }
  await t.click('简体');
  await t.see('手机');
  for (const x of [t, idle, left, o, brb]) {
    x.problems = x.problems.filter(m => !/WebSocket connection/.test(m));                    // 重開的那一下一定會有
    x.clean();
    assert.deepEqual(x.replies.filter(([s, url]) => s === 404 && !url.endsWith('icon.svg')), []);      // 分頁的小圖示，瀏覽器有時換頁前還會再要一次舊的
  }
});

await test('後端沒有寫出任何錯誤', () => {
  assert.deepEqual(logs.filter(l => !/聊天室斷線|恢復正常|叫它重新開始|信寄不出去：SMTPSenderRefused 451/.test(l) && !l.includes(UNCHECKED)), []);
});

console.log(bad ? `${bad} 項沒過` : '全部通過');
close();
chrome.kill();
process.exit(bad ? 1 : 0);

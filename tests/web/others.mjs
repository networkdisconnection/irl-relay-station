// 另外兩種瀏覽器引擎：WebKit（iPhone 的 Safari、Moblin 裡的瀏覽器和浮層）和 Firefox。
// 走標準的 WebDriver 協定，不用套件。這裡看的是：打得開、操作得動、沒有錯誤。版面和細節由 browser.mjs 用 Chrome 測。
// 要先把 live.irl.test 指到 127.0.0.1（tests/ci.sh 會做），而且在 xvfb-run 裡跑。
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { close, LIVE, logs, OUT, PASS, PHOTO, photoArrived, serve, sleep, stage } from './stage.mjs';

// WebKit 用 GTK 3 的那一版：GTK 4 的不能用 WebDriver 按滑鼠
const ENGINES = {
  WebKit: { port: 4444, driver: 'WebKitWebDriver', caps: { browserName: 'MiniBrowser', 'webkitgtk:browserOptions': { binary: '/usr/lib/x86_64-linux-gnu/webkit2gtk-4.1/MiniBrowser', args: ['--automation'] } } },
  Firefox: { port: 4445, driver: 'geckodriver', caps: { browserName: 'firefox', 'moz:firefoxOptions': { args: ['-headless'], prefs: { 'intl.accept_languages': 'zh-TW' } } } } };

/** 從頭捲到尾，「功能」頁的預覽蓋住了哪些按得到的東西 */
const COVERED = `() => {
  const bad = new Set(), back = scrollY, prev = document.querySelector('.prev');
  for (let y = 0; y < document.documentElement.scrollHeight; y += 150) {
    scrollTo({ top: y, behavior: 'instant' });
    const p = prev.getBoundingClientRect();
    for (const e of document.querySelectorAll('.feats :is(.sw, button, a, summary, select, input)')) {
      const r = e.getBoundingClientRect();
      if (r.width && p.left < r.right - 1 && r.left < p.right - 1 && p.top < r.bottom - 1 && r.top < p.bottom - 1) bad.add(e.closest('li')?.dataset.name || e.textContent.trim().slice(0, 12));
    }
  }
  scrollTo({ top: back, behavior: 'instant' });
  return [...bad];
}`;
const LISTEN = `() => {
  if (window.problems) return;
  window.problems = [], window.said = [];
  for (const n of ['error', 'unhandledrejection', 'securitypolicyviolation']) addEventListener(n, e => window.problems.push(n + '：' + (e.message || e.reason || e.blockedURI)));
  const say = console.error;
  console.error = (...a) => { window.said.push(a.join(' ')); say.apply(console, a); };
}`;
/** 不換行的空格（text.js 的 tie）只影響折行，找字的時候當成一般的空格。 */
const PLAIN = ".replaceAll('\\u00a0', ' ')";
/** 找一個看得到的東西。有對話框開著時，只在對話框裡找。 */
const FIND = `(kind, text) => {
  const root = document.querySelector('dialog[open]') || document, say = e => e.textContent.trim()${PLAIN};
  const all = [...root.querySelectorAll(kind)].filter(e => e.getBoundingClientRect().width && getComputedStyle(e).visibility !== 'hidden');
  return all.find(e => say(e) === text) || all.find(e => say(e).startsWith(text)) || null;
}`;

class Browser {
  static async open({ port, driver, caps }) {
    const b = new Browser();
    b.base = `http://127.0.0.1:${port}`;
    b.driver = spawn(driver, [`--port=${port}`], { stdio: 'ignore', env: { ...process.env, WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS: '1', LIBGL_ALWAYS_SOFTWARE: '1' } });      // 用完就丟的機器，沙箱要的權限它沒有
    for (let i = 0; ; i++) {
      try { await fetch(`${b.base}/status`); break; } catch { assert.ok(i < 50, `${driver} 沒有起來`); await sleep(200); }
    }
    const s = await b.ask('POST', '/session', { capabilities: { alwaysMatch: { acceptInsecureCerts: true, ...caps } } });
    b.path = `/session/${s.sessionId}`;
    b.version = `${s.capabilities.browserName} ${s.capabilities.browserVersion}`;
    return b;
  }

  async ask(method, path, data) {
    const r = await fetch(this.base + path, { method, body: data && JSON.stringify(data), headers: data ? { 'Content-Type': 'application/json; charset=utf-8' } : {} }), { value } = await r.json();
    if (!r.ok) throw new Error(`${method} ${path.split('/').pop()}：${value.error} ${value.message}`);
    return value;
  }

  do(method, path, data) { return this.ask(method, this.path + path, data); }
  run(code, ...args) { return this.do('POST', '/execute/sync', { script: `return (${code})(...arguments)`, args }); }
  text() { return this.run('() => document.body.innerText'); }

  /** 等到新的一頁真的載入了才往下：舊的那一頁很忙時（在畫地圖），WebDriver 會提早回來。 */
  async goto(url) {
    await this.run('() => { window.leaving = true; }');
    await this.do('POST', '/url', { url });
    await this.until('新的一頁', "() => !window.leaving && document.readyState === 'complete'");
    await this.run(LISTEN);
  }

  size(width, height) { return this.do('POST', '/window/rect', { width, height }); }

  async until(what, code, args = [], ms = 15_000) {
    for (const end = Date.now() + ms; ; await sleep(150)) {
      const v = await this.run(code, ...args).catch(e => { if (Date.now() > end) throw e; });
      if (v) return v;
      if (Date.now() > end) throw new Error(`等不到：${what}\n畫面上是：${(await this.text()).slice(0, 600)}`);
    }
  }

  see(words, ms) { return this.until(words, `w => document.body.innerText${PLAIN}.includes(w)`, [words], ms); }

  /** 真的按下去：先捲到中間，被蓋住的話 WebDriver 會說。它自己只捲到剛好看得到，「功能」頁上面固定著預覽，會壓到。 */
  async press(what, code, args) {
    const found = await this.until(what, code, args), e = Object.values(found)[0];
    await this.run("e => e.scrollIntoView({ block: 'center', behavior: 'instant' })", found);
    await this.do('POST', `/element/${e}/click`, {});
    return e;
  }

  click(text, kind = 'button,a,summary') { return this.press(text, FIND, [kind, text]); }
  tab(name) { return this.press(name, "t => [...document.querySelectorAll('#tabs button')].find(b => b.textContent === t)", [name]); }
  inside(title, kind) { return this.press(title, `(t, k) => { const h = [...document.querySelectorAll('strong,h2,h3')].find(e => e.textContent.trim() === t); return h && (h.closest('li') || h.closest('section')).querySelector(k); }`, [title, kind]); }

  /** 打開一項功能，等清單重畫完：打開後會多出設定，下面的會往下移，太快按下一個會按錯地方。 */
  async turnOn(title) {
    await this.inside(title, 'input.sw');
    await this.until(`${title}打開了`, `t => [...document.querySelectorAll('.feat li')].some(li => li.querySelector('strong').textContent.trim() === t && li.querySelector('input.sw').checked && li.querySelector('details'))`, [title]);
  }

  async fill(label, value) {
    const e = await this.press(label, `t => { const l = (${FIND})('label', t); return l && l.querySelector('input'); }`, [label]);
    await this.do('POST', `/element/${e}/value`, { text: value });
  }

  async shot(name) { writeFileSync(join(OUT, `${name}.png`), Buffer.from(await this.do('GET', '/screenshot'), 'base64')); }

  async clean() { assert.deepEqual(await this.run('() => window.problems'), []); }

  async close() {
    await this.do('DELETE', '').catch(() => {});
    this.driver.kill();
  }
}

/** 懶人包的選項：最上面那一行跟著變，往下捲也留在頁籤下面、沒有被蓋住；兩個選項一人一半。 */
const PICKED = `() => {
  const sum = document.querySelector('.sum'), r = sum.getBoundingClientRect(), top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2), wide = e => e.getBoundingClientRect().width;
  return {
    now: sum.textContent.includes('60'),
    stays: sum.contains(top) && r.top >= document.querySelector('#tabs').getBoundingClientRect().bottom - 2 && r.bottom < 150,
    halves: [...document.querySelectorAll('.seg')].every(s => s.children.length !== 2 || Math.abs(wide(s.children[0]) - wide(s.children[1])) < 1) };
}`;

async function walk(name, b) {
  const f = await stage('user', { name: name.toLowerCase(), nick: `用 ${name} 的` }), guest = `${name.toLowerCase()}-guest`;
  await b.size(430, 900);
  await stage('guest', { name: guest });                               // 只註冊的人：示範的頁面動得了，登出之後換另一個人登入
  await b.goto(`${LIVE}/`);
  await b.fill('帳號', guest);
  await b.fill('密碼', PASS);
  await b.click('登入', 'button.main');                                 // 首頁的介紹裡也有一個「登入」，那是連結
  await b.see('你正在試用');
  await b.click('手機斷線', '.s-demo label');
  await b.until('狀態變成斷線', "() => document.querySelector('.sign h2').textContent === '手機斷線' && document.querySelector('.tv').textContent === '馬上回來'");
  await sleep(500);                                                    // 剛變就截圖的話，WebKit 給的是上一格
  await b.shot(`${name}-trial`);
  await b.tab('申請直播');
  await b.see('你想怎麼使用');
  await b.click('登出');
  await b.see('帳號或 Email');
  await b.run(LISTEN);
  await b.fill('帳號', name.toLowerCase());
  await b.fill('密碼', PASS);
  await b.click('登入', 'button.main');
  await b.see('過幾秒觀眾就能看到');
  await stage('phone', { who: f.who });
  await b.see('直播順暢', 25_000);                                     // 狀態由 WebSocket 推過來
  await b.shot(`${name}-live`);
  await b.click('暫離');
  await b.see('暫離中');
  await b.click('我回來了');
  await b.see('直播順暢');
  await b.click('結束直播');
  await b.see('要結束直播嗎？');
  await b.click('結束直播');
  await b.see('觀眾還看不到你的畫面');

  await b.tab('懶人包');
  await b.see('選好你要用的設備');
  await b.click('更多選項');
  await b.click('60', '.pick label');
  assert.deepEqual(await b.run(PICKED), { now: true, stays: true, halves: true });
  await sleep(500);
  await b.shot(`${name}-pick`);
  await b.click('產生手機設定');
  await b.until('QR code', "() => document.querySelector('svg.qr path, svg.qr rect') && true");
  await b.until('Moblin 的連結', `() => Boolean(document.querySelector('a[href^="moblin://?"]'))`);
  await b.shot(`${name}-help`);
  await b.tab('設定');
  await b.see('已連接的裝置');
  const wide = await b.run('() => [document.documentElement.scrollWidth - document.documentElement.clientWidth, innerWidth]');
  assert.ok(wide[0] <= 0, `寬 ${wide[1]} 時，設定頁橫向超出 ${wide[0]} px`);
  await b.run(PHOTO);
  await b.until('選圖片的對話框', "() => Boolean(document.querySelector('dialog canvas'))");
  await b.shot(`${name}-picture`);
  await b.click('使用這張圖片');
  await b.until('自己的圖片', "() => { const i = document.querySelector('.set img.card'); return i && !document.querySelector('dialog') && i.complete && i.naturalWidth > 0; }", [], 30_000);
  await photoArrived();

  await b.tab('功能');
  await b.see('28°C');
  for (const x of ['速度和里程', '地圖', '字幕']) await b.turnOn(x);
  assert.deepEqual(await b.run(COVERED), [], '手機：預覽蓋住了按得到的東西');
  await b.see('已儲存');                                                // 跳出來的提示不能擋住下面的按鈕
  assert.ok(await b.run("() => { const t = document.getElementById('toast'), r = t.getBoundingClientRect(); return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) !== t; }"), '提示擋住了下面的東西');
  await b.size(1200, 900);                                              // 電腦：分成兩欄，預覽在右邊跟著捲
  await b.until('分成兩欄', "() => innerWidth > 1000");
  assert.deepEqual(await b.run(COVERED), [], '電腦：預覽蓋住了按得到的東西');
  const at = await b.run("() => { [...document.querySelectorAll('.feat .sw')].at(-1).scrollIntoView({ block: 'center', behavior: 'instant' }); const r = document.querySelector('.prev').getBoundingClientRect(); return [r.top, r.bottom, innerHeight].map(Math.round); }");
  assert.ok(at[0] > 40 && at[1] < at[2], `電腦：捲到最後一個開關時，看不到預覽：${at}`);
  await b.size(430, 900);
  await b.until('變回一欄', "() => innerWidth < 700");
  await b.click('連接手機定位');
  await b.see('還沒收到位置');
  await stage('walk', { who: f.who });
  await b.see('定位正常');
  await b.click('iPhone 的 Moblin', 'label');
  await b.click('產生網址');
  const url = await b.until('浮層網址', `at => [...document.querySelectorAll('.copyable code')].map(e => e.textContent).find(t => t.startsWith(at))`, [`${LIVE}/o#`]);
  await b.shot(`${name}-feat`);
  await b.clean();

  await b.size(1280, 800);                                             // 浮層：在 iPhone 上由 Moblin 用 WebKit 畫
  await stage('break', { name: 'map/maplibre-gl.mjs' });            // 地圖的程式第一次載不到，過幾秒自己再試
  await b.goto(url);
  await b.see('台北 28°C');
  await b.see('km/h');
  const gl = await b.run("() => Boolean(document.createElement('canvas').getContext('webgl2'))");
  if (gl) await b.until('地圖', "() => Boolean(document.querySelector('.map canvas')) && !document.querySelector('.map').hidden", [], 60_000);
  await sleep(2500);
  if (gl) assert.deepEqual(...await b.run("() => [document.querySelector('.map canvas'), document.querySelector('.map')].map(e => [e.clientWidth, e.clientHeight])"), '地圖要填滿它的框');
  await b.shot(`${name}-overlay`);
  await b.clean();
  await b.goto(url.replace('/o#', '/o?only=away#'));
  await b.see('暫時離開，馬上回來');
  await b.clean();
  return `${b.version}${gl ? '' : '，這個環境沒有 WebGL，沒看地圖'}`;
}

await serve(443);
let bad = 0;
for (const [name, how] of Object.entries(ENGINES)) {
  const t = Date.now();
  let b;
  try {
    b = await Browser.open(how);
    console.log(`  ok    ${name}（${await walk(name, b)}，${((Date.now() - t) / 1000).toFixed(0)} 秒）`);
  } catch (e) {
    bad++;
    console.log(`  FAIL  ${name}\n${String(e.stack || e).split('\n').slice(0, 30).map(l => `          ${l}`).join('\n')}`);
    console.log(`          頁面說：${JSON.stringify(await b?.run('() => [window.problems, window.said]').catch(String))}`);
    await b?.shot(`FAIL-${name}`).catch(() => {});
  }
  await b?.close();
}
assert.deepEqual(logs.filter(l => !/聊天室斷線|恢復正常/.test(l)), []);
close();
process.exit(bad ? 1 : 0);

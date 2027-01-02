// 網頁的靜態檢查，不用裝任何套件，也不用瀏覽器：node --experimental-vm-modules tests/web/check.mjs
import assert from 'node:assert/strict';
import { cpSync, existsSync, mkdtempSync, readdirSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import vm from 'node:vm';
import { gzipSync } from 'node:zlib';
import { odd } from './han.mjs';

const ROOT = fileURLToPath(new URL('../..', import.meta.url)), WEB = join(ROOT, 'app/web'), read = f => readFileSync(f, 'utf8');
const walk = d => readdirSync(d).flatMap(f => (statSync(join(d, f)).isDirectory() ? walk(join(d, f)) : [join(d, f)]));

// 後端把 shared 和各自的資料夾攤平在 /s/ 底下，這裡照做一份
const tmp = mkdtempSync(join(tmpdir(), 'web-'));
const sites = Object.fromEntries(['site', 'admin'].map(name => {
  const to = join(tmp, name);
  cpSync(join(WEB, 'shared'), to, { recursive: true });
  cpSync(join(WEB, name), to, { recursive: true });
  writeFileSync(join(to, 'package.json'), '{"type":"module"}');
  return [name, to];
}));
const own = Object.values(sites).flatMap(walk).filter(f => !f.includes('/map/') && !f.endsWith('package.json'));
const scripts = own.filter(f => f.endsWith('.js')), pages = own.filter(f => f.endsWith('.html')), show = f => relative(tmp, f);
const load = name => import(pathToFileURL(join(sites.site, name)));
const python = walk(join(ROOT, 'app/relay')).filter(f => f.endsWith('.py'));

let bad = 0;
async function test(name, fn) {
  try {
    const note = await fn();
    console.log(`  ok    ${name}${note ? `（${note}）` : ''}`);
  } catch (e) {
    bad++;
    console.log(`  FAIL  ${name}\n${String(e.stack || e).split('\n').slice(0, 12).map(l => `          ${l}`).join('\n')}`);
  }
}

const tw = (await load('tw.js')).default, cn = (await load('cn.js')).default;

await test('每個檔案的語法，和它們互相匯入的名稱', async () => {
  const wrong = [];
  for (const root of Object.values(sites)) {
    const seen = new Map(), module = f => {
      if (!seen.has(f)) seen.set(f, new vm.SourceTextModule(read(f), { identifier: f, initializeImportMeta() {} }));
      return seen.get(f);
    };
    for (const f of scripts.filter(f => f.startsWith(root))) {
      try {
        const m = module(f);
        if (m.status === 'unlinked') await m.link((what, from) => module(join(dirname(from.identifier), what)));
      } catch (e) { wrong.push(`${show(f)}：${e.message}`); }
    }
  }
  assert.deepEqual(wrong, []);
  return `${scripts.length} 個檔`;
});

await test('匯入了都有用到，動態載入的檔案都在', () => {
  const wrong = [];
  for (const f of scripts) {
    const text = read(f);
    for (const [all, names, star] of text.matchAll(/^import (?:\{([^}]*)\}|\* as (\w+)) from/gm)) {
      const rest = text.replace(all, '');
      for (const n of (names || star).split(',').map(x => x.trim().split(' as ').pop()).filter(Boolean)) if (!new RegExp(`(?<![\\w$])${n.replace('$', '\\$')}(?![\\w$])`).test(rest)) wrong.push(`${show(f)} 沒有用到 ${n}`);
    }
    for (const [, name] of text.matchAll(/import\([`']\.\/([\w./-]+)/g)) if (!existsSync(join(dirname(f), name))) wrong.push(`${show(f)} 找不到 ${name}`);
  }
  for (const f of pages) for (const [, name] of read(f).matchAll(/"\/s\/([^"]+)"/g)) if (!existsSync(join(tmp, show(f).split('/')[0], name))) wrong.push(`${show(f)} 找不到 /s/${name}`);
  for (const f of scripts) {
    const text = read(f);
    for (const [, name] of text.matchAll(/new URL\('\.\/([\w./-]+)', import\.meta\.url\)/g)) if (!existsSync(join(dirname(f), name))) wrong.push(`${show(f)} 找不到 ${name}`);
    if (/['"`]\/s\//.test(text)) wrong.push(`${show(f)}：檔案的網址裡有版本，不能寫死 /s/…，要用 import.meta.url`);
  }
  assert.deepEqual(wrong, []);
});

await test('存在電腦裡的那一份，控制頁和浮層要用的都有', () => {
  const list = read(join(sites.site, 'sw.js')).match(/PARTS = \[([^\]]+)\]/)[1].match(/[\w-]+\.\w+/g), need = new Set();
  const follow = f => {
    if (need.has(f)) return;
    need.add(f);
    for (const [, name] of read(join(sites.site, f)).matchAll(/(?:from '\.\/|"\/s\/|URL\('\.\/)([\w.-]+)/g)) follow(name);
  };
  for (const f of ['agent.html', 'o.html']) { follow(f); need.delete(f); }
  assert.deepEqual([...need].sort(), list.sort());
  return `${list.length} 個檔`;
});

await test('OBS 的場景檔照著約定（docs/obs-template.md），換成簡體也是', async () => {
  const { filled } = await load('guide.js'), raw = read(join(sites.site, 'obs-template.json')), has = { pull: 'srt://a?x=1', agent: 'https://a/agent#k1', overlay: 'https://a/o#k2', level: 5 };
  globalThis.location = { origin: 'https://a' };
  const [tw2, cn2] = [false, true].map(cn => filled(raw, has, cn)), han = x => [...new Set(x.match(/"[^"]*\p{Script=Han}[^"]*"/gu))];
  assert.equal(filled(raw, has), tw2);
  assert.ok(!/\{\{/.test(tw2 + cn2) && JSON.parse(cn2).sources.length === JSON.parse(tw2).sources.length);
  const known = [...readFileSync(join(ROOT, 'app/relay/obs.py'), 'utf8').matchAll(/'(?:open|live|low|brb|away|end)': \(([^)]+)\)/g)].map(([, x]) => x.match(/[^', ]+/g)).map(x => [x[0], x.at(-1)]);
  for (const [a, b] of known) assert.ok(han(tw2).includes(`"${a}"`) && han(cn2).includes(`"${b}"`) && cn.sceneNames.includes(b) && tw.sceneNames.includes(a), a);
  assert.equal(odd('cn', han(cn2).join('')), '');
  for (const x of JSON.parse(cn2).sources.filter(s => s.id === 'scene')) for (const i of x.settings.items) assert.ok(JSON.parse(cn2).sources.some(s => s.name === i.name), i.name);
  const text = raw, t = JSON.parse(text), wrong = [], need = (ok, what) => { if (!ok) wrong.push(what); };
  const scene = names => t.sources.find(s => s.id === 'scene' && names.includes(s.name)), using = what => t.sources.filter(s => JSON.stringify(s.settings).includes(what));
  need(t.name && t.current_scene, '沒有 name 或 current_scene，OBS 不讓人匯入');
  for (const [, role, names] of readFileSync(join(ROOT, 'app/relay/obs.py'), 'utf8').matchAll(/'(open|live|low|brb|away|end)': \(([^)]+)\)/g)) need(scene(names), `少了場景 ${role}`);
  const [phone, ...more] = using('{{PULL}}'), [agent] = using('/agent#{{AGENT}}');
  need(phone && !more.length, '手機的畫面要剛好一個來源');
  need(phone.settings.is_local_file === false && phone.settings.reconnect_delay_sec === 5 && phone.settings.restart_on_activate === false && !phone.settings.close_when_inactive, '手機的畫面：重連要 5 秒，切場景時不能重新連線');
  need(agent && agent.settings.shutdown === false && agent.settings.webpage_control_level === '{{LEVEL}}', '控制頁：沒顯示時不能關掉，權限要留給網頁填');
  need(!JSON.stringify(scene(['暫離', '暂离']).settings).includes(`"${phone.name}"`), '暫離的場景不能有手機的畫面');
  need([...text.matchAll(/\{\{(\w+)\}\}/g)].every(([, k]) => ['SITE', 'PULL', 'AGENT', 'OVERLAY', 'LEVEL'].includes(k)), '有不認得的空格');
  need(!/https?:|srt:|rtmps?:|[A-Z]:[\\/]|\/(home|Users)\//.test(text), '有真的網址或檔案路徑');
  assert.deepEqual(wrong, []);
});

/** 後端送出去之前會拿掉註解（web.py 的 NOTES），這裡用同一條規則。 */
const NOTES = Object.fromEntries([...read(join(ROOT, 'app/relay/web.py')).matchAll(/'(\.\w+)': re\.compile\(rb'(.+?)', (re\.[^)]+)\)/g)].map(([, kind, rule, flags]) => [kind, new RegExp(rule, `g${flags.toLowerCase().replace(/re\.|[ |]/g, '')}`)]));
const kindOf = f => f.slice(f.lastIndexOf('.')), bare = (f, text) => (NOTES[kindOf(f)] ? text.replace(NOTES[kindOf(f)], x => x.replace(/[^\n]/g, '')) : text);

await test('送出去的程式只少了註解，其他都一樣', () => {
  assert.deepEqual(Object.keys(NOTES), ['.js', '.css']);
  const wrong = [], ok = text => { try { return Boolean(new vm.SourceTextModule(text, { initializeImportMeta() {} })); } catch { return false; } };
  let n = 0;
  for (const f of scripts) {
    const text = read(f), sent = bare(f, text);
    if (!ok(sent) || sent.split('\n').length !== text.split('\n').length || /^\s*(\/\/|\/\*)/m.test(sent)) wrong.push(show(f));
    // 每一段都換成一定不通的字：還讀得通的話，表示那裡是一段文字，不是註解
    for (const m of text.matchAll(NOTES['.js'])) { n++; if (ok(`${text.slice(0, m.index)}\n)(\n${text.slice(m.index + m[0].length)}`)) wrong.push(`${show(f)}：${m[0].slice(0, 40)}`); }
  }
  assert.deepEqual(wrong, []);
  return `${n} 段註解`;
});

await test('貼網址時的預覽：標題、說明和圖都有，圖的大小跟寫的一樣', () => {
  const page = read(join(sites.site, 'index.html')), says = Object.fromEntries([...page.matchAll(/<meta (?:name|property)="([\w:]+)" content="([^"]*)">/g)].map(([, k, v]) => [k, v])), png = readFileSync(join(sites.site, 'share.png'));
  assert.deepEqual([says['og:title'], says['og:image'], says['twitter:card']], [`${tw.brand.join(' ')} — ${tw.front.title}`, 'https://live.example.com/share.png', 'summary_large_image']);
  assert.ok(says.description === says['og:description'] && says.description.length <= 100, `${says.description.length} 個字`);
  assert.ok(png.subarray(1, 4).toString() === 'PNG' && png.length <= 200_000, `${png.length} bytes`);
  assert.deepEqual([png.readUInt32BE(16), png.readUInt32BE(20)], [Number(says['og:image:width']), Number(says['og:image:height'])]);
  assert.ok(!('og:url' in says));                   // 邀請連結貼出去之後，有些軟體會改成打開 og:url，邀請碼就不見了
  return `圖 ${Math.round(png.length / 1000)} KB`;
});

await test('不超過 100 KB，不連外面的資源', async () => {
  // 從首頁開始，找出網站會載入的每一個檔案。浮層、控制頁和地圖是另外的頁面；兩種語言只會載入一種，長度差不多
  const files = new Set(), follow = f => {
    if (files.has(f) || f === 'cn.js') return;
    files.add(f);
    if (!/\.(js|html)$/.test(f)) return;
    for (const [, name] of read(join(sites.site, f)).matchAll(/(?:from '\.\/|"\/s\/|URL\('\.\/|import\('\.\/)([\w.-]+)/g)) follow(name);
  };
  follow('index.html');
  const size = [...files].reduce((n, f) => n + gzipSync(bare(f, read(join(sites.site, f)))).length, 0);
  assert.ok(files.has('settings.js') && files.has('demo.js') && files.has('obs-template.json') && !files.has('o.js') && files.size > 20, [...files].join());
  assert.ok(size <= 100_000, `壓縮後 ${size}`);
  // 唯一的例外是登入和註冊時的 Cloudflare 驗證，它規定只能從那裡載入。載不到也能登入，見 enter.js。其他的只是連結
  const allowed = new Set(['https://live.example.com/share.png', 'https://www.twitch.tv/${twitch}', 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit', 'http://www.w3.org/2000/svg', 'https://open-meteo.com/', 'https://www.openstreetmap.org/copyright', ...Object.values((await load('apps.js')).APPS).map(([, url]) => url)]), wrong = [];
  for (const f of own) for (const [url] of read(f).matchAll(/https?:\/\/[^\s'"`)<]+/g)) if (!allowed.has(url)) wrong.push(`${show(f)}：${url}`);
  assert.deepEqual(wrong, []);
  return `整個網站 ${Math.round(size / 1000)} KB`;
});

await test('沒有會被 CSP 擋下，或把文字當成 HTML 的寫法', () => {
  const wrong = [];
  for (const f of own) for (const [i, line] of read(f).split('\n').entries()) if (/innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|srcdoc|cssText|\sstyle=["'`]|\son\w+="|<style|javascript:/.test(line)) wrong.push(`${show(f)}:${i + 1}`);
  for (const f of pages) for (const [tag] of read(f).matchAll(/<script[^>]*>/g)) if (!tag.includes(' src="/s/')) wrong.push(`${show(f)}：${tag}`);
  assert.deepEqual(wrong, []);
});

const holes = s => [...s.matchAll(/\{(\w+)\}/g)].map(m => m[1]).sort().join();

await test('繁體和簡體的文字一一對應', () => {
  const wrong = [];
  let n = 0;
  (function same(a, b, at) {
    if (typeof a !== typeof b || Array.isArray(a) !== Array.isArray(b)) return wrong.push(`${at}：種類不同`);
    if (!['string', 'object'].includes(typeof a)) return wrong.push(`${at}：只能放字。數字到了網頁上會變成物件（text.js 的 worded）`);
    if (typeof a === 'string') {
      n++;
      if (holes(a) !== holes(b) || !a !== !b) wrong.push(`${at}：{…} 不同`);
      return undefined;
    }
    for (const k of new Set([...Object.keys(a), ...Object.keys(b)])) k in a && k in b ? same(a[k], b[k], `${at}.${k}`) : wrong.push(`${at}.${k}：只有一邊有`);
    return undefined;
  }(tw, cn, 'T'));
  assert.deepEqual(wrong, []);
  return `${n} 段`;
});

await test('繁體裡沒有簡體字，簡體裡沒有繁體字', async () => {
  const texts = x => (typeof x === 'string' ? [x] : Object.values(x).flatMap(texts));
  for (const [lang, T] of [['tw', tw], ['cn', cn]]) assert.equal(odd(lang, texts({ ...T, other: '' }).join('')), '', lang);
});

await test('懶人包幫忙取的裝置名稱，兩種語言都換得過去', async () => {
  const { called, speak } = await load('text.js'), names = T => [T.phoneName, T.pcName, T.watchName, T.loc, ...Object.values(T.putWhere).map(([x]) => x)];
  globalThis.document = { documentElement: {} };
  for (const [mine, other] of [[tw, cn], [cn, tw]]) {
    speak(mine);
    assert.deepEqual([names(other).map(called), names(mine).map(called), called('阿海的 iPhone')], [names(mine), names(mine), '阿海的 iPhone']);
  }
  delete globalThis.document;
});

await test('沒有用不到的文字', () => {
  const code = scripts.filter(f => f.includes('/site/') && !/(tw|cn)\.js$/.test(f)).map(read).join('\n');
  const picked = [...code.matchAll(/\{([^{}]*)\} = T\b/g)].map(m => m[1]).join();         // const { front: F } = T
  assert.deepEqual(Object.keys(tw).filter(k => !['relay', 'obs', 'via'].includes(k) && !new RegExp(`\\b[Tt]\\.${k}\\b`).test(code) && !new RegExp(`\\b${k}\\b`).test(picked)), []);
});

await test('稱呼：一律寫「使用者」，不寫「朋友」', () => {
  const files = [...own, ...python, ...['ctl', 'README.md', 'docs/operations.md', 'docs/setup.md', 'compose.yml', '.env.example', 'guard/guard.nft'].map(f => join(ROOT, f))];
  assert.deepEqual(files.filter(f => /朋友|friend/i.test(read(f))).map(f => relative(f.startsWith(tmp) ? tmp : ROOT, f)), []);
});

await test('後端每一個錯誤代號和事件都有文字', () => {
  const only = ['access', 'noaccess', 'full', 'region', 'nohuman', 'slots'], admin = read(join(WEB, 'admin/admin.js')), wrong = [], codes = new Set(), kinds = new Set(['lost', 'weak', 'frozen']);
  for (const f of python) {
    const text = read(f);
    for (const [, c] of text.matchAll(/Refused\('(\w+)'/g)) codes.add(c);
    for (const [, a, b] of text.matchAll(/note\([^,\n]+, '(\w+)'(?: if [^'\n]+ else '(\w+)')?/g)) [a, b].filter(Boolean).forEach(k => kinds.add(k));
  }
  for (const c of codes) if (!only.includes(c) && !tw.err[c]) wrong.push(`錯誤 ${c}`);
  for (const c of [...only, 'gone', 'value', 'text', 'contact', 'notlive', 'origin', 'offline']) if (!admin.includes(`${c}: '`)) wrong.push(`管理頁的錯誤 ${c}`);
  for (const k of kinds) if (!tw.ev[k] && !['obs', 'fine', 'prog'].includes(k)) wrong.push(`事件 ${k}`);
  assert.ok(codes.size > 25 && kinds.size > 12, `只找到 ${codes.size} 個錯誤、${kinds.size} 種事件`);
  assert.deepEqual(wrong, []);
  return `${codes.size} 個錯誤、${kinds.size} 種事件`;
});

// ── 直播頁的每一種狀態 ──

const model = await load('model.js'), { fill, worded } = await load('text.js');
/** 不換行的空格（text.js 的 tie）只影響折行，比對的時候當成一般的空格。 */
const plain = x => JSON.parse(JSON.stringify(x ?? null).replaceAll('\u00a0', ' ')), [behind, look, checks, happened] = ['behind', 'look', 'checks', 'happened'].map(k => (...a) => plain(model[k](...a)));

await test('數字和單位、按鈕的名稱、箭頭後面的字，不會拆成兩行', () => {
  const shown = () => fill('超過 {n} 天，請按「設定 OBS」，再到“设置 → 视频”打開 App 的設定，或到「創作者儀表板 → 設定 → 實況」複製', { n: 90 }).replaceAll('\u00a0', '_');
  assert.equal(shown(), '超過 90_天，請按「設定_OBS」，再到“设置_→_视频”打開 App 的設定，或到「創作者儀表板 →_設定 →_實況」複製');
  globalThis.innerWidth = 390;                       // 手機上，名稱在空格的地方換行，才不會變成「設／定 OBS」
  assert.equal(shown(), '超過 90_天，請按「設定 OBS」，再到“设置 →_视频”打開 App 的設定，或到「創作者儀表板 →_設定 →_實況」複製');
  delete globalThis.innerWidth;
});
const said = Object.fromEntries([['tw', tw], ['cn', cn]].map(([k, raw]) => [k, Object.fromEntries(['ios', 'and'].map(ph => [ph, worded(raw, raw.phone[ph])]))]));      // 換成那種手機的說法，跟網頁一樣
const PHONE = { kind: 'srt', kbps: 5000, wait: 3000, rtt: 40, loss: .4, lost: 3, size: [1920, 1080], tracks: ['H264', 'MPEG-4 Audio'], ok: true, wrong: null };
const base = { t: 'state', at: 10_000, state: 'ok', mode: 'relay', air: 'on', since: 6000, auto: true, tried: true, hold: false, gone: null, left: null, phone: PHONE, prog: null, refused: null, obs: null, pc: true,
  out: 'forwarding', block: null, solo: null, agent: null, line: null, used: { live: 1e9, month: 5e9, quota: 3e11 }, backup: false };
const AGENT = { scene: 'live', streaming: true, full: true }, OBS = { ...base, mode: 'obs', out: null, agent: AGENT, obs: { rtt: 10, resent: 0 } };
const GOOD = { secs: 60, good: true, slow: false, kbps: 4500 }, PROG = { ...PHONE, kbps: 4500, line: null }, VIA = { ...OBS, mode: 'via', out: 'forwarding', prog: PROG };
const REST = { air: 'off', since: null, state: 'ready', out: 'idle', prog: null, agent: { ...AGENT, streaming: false } };      // 還沒開播，OBS 也還沒串流

await test('常見的狀況：字、顏色、按鈕', () => {
  const rows = [      // [說明, 狀態, 標題, 顏色, 按鈕（＊＝主要，-＝不能按）]
    ['還沒試播過', { ...base, air: 'off', state: 'ready', tried: false, phone: null }, '先試播一次', 'idle', 'trial*'],
    ['按開始就會自動開播', { ...base, air: 'off', state: 'ready', phone: null }, '準備好了', 'idle', 'trial*'],
    ['關掉自動開播', { ...base, air: 'off', state: 'ready', auto: false, phone: null }, '準備好了', 'idle', 'start*- trial'],
    ['關掉自動開播，手機連上了', { ...base, air: 'off', state: 'ready', auto: false }, '手機已連上', 'idle', 'start*'],
    ['沒有金鑰', { ...base, air: 'off', state: 'ready', block: 'notarget', phone: null }, '還沒填寫金鑰', 'idle', 'setkey*'],
    ['站長暫停了這個人', { ...base, air: 'off', state: 'ready', block: 'barred', reason: '請先跟我聯絡', phone: null }, '你的直播已經暫停', 'idle', 'start*-'],
    ['站長暫停了，但是 OBS 還在自己播', { ...OBS, state: 'lost', block: 'barred', reason: '', phone: null, gone: 9 }, '你的直播已經暫停', 'idle', 'stop*'],
    ['站長暫停了所有人，OBS 還在自己播，這裡叫不動', { ...OBS, state: 'lost', block: 'paused', phone: null, gone: 9, agent: { ...AGENT, full: false } }, '目前暫停直播', 'idle', 'stop*-'],
    ['試播，還沒連上', { ...base, air: 'trial', state: 'trial', phone: null, out: 'idle' }, '試播中', 'rest', 'tried*- untrial'],
    ['試播，手機連過來但少了 passphrase', { ...base, air: 'trial', state: 'trial', phone: null, refused: 'nopass', out: 'idle' }, '手機設定少了 Passphrase', 'care', 'tried*- untrial'],
    ['還沒開播，手機同時用兩個網路，沒有 passphrase', { ...base, air: 'off', state: 'ready', phone: null, refused: 'bonded' }, '聚合連不上', 'care', 'setph* trial'],
    ['還沒開播，手機的連線碼不對', { ...base, air: 'off', state: 'ready', phone: null, refused: 'badcode' }, '有裝置連不上', 'care', 'setph* trial'],
    ['斷線時不說這個，先說還有多久會結束', { ...base, state: 'lost', phone: null, refused: 'nopass', gone: 12, left: 580 }, '手機斷線', 'stop', 'away* stop'],
    ['試播，都通了', { ...base, air: 'trial', state: 'trial', line: { secs: 60, good: true, slow: false, kbps: 5000 } }, '試播成功', 'go', 'tried* untrial'],
    ['試播，線路不好也可以完成', { ...base, air: 'trial', state: 'trial', line: { secs: 60, good: false, slow: true, kbps: 1800 } }, '試播中', 'rest', 'tried* untrial'],
    ['直播順暢', base, '直播順暢', 'go', 'away* stop'],
    ['訊號變弱', { ...base, state: 'low', phone: { ...PHONE, kbps: 500 } }, '訊號變弱', 'care', 'away* stop'],
    ['手機的網路在排隊', { ...base, state: 'low', phone: { ...PHONE, kbps: 900, rtt: 12_400 } }, '畫面延遲變長', 'care', 'away* stop'],
    ['手機的網路在排隊，用電腦的 OBS', { ...OBS, state: 'low', obs: { ...OBS.obs, wait: 500 }, phone: { ...PHONE, rtt: 6000 } }, '畫面延遲變長', 'care', 'away* stop'],
    ['手機斷線', { ...base, state: 'lost', phone: null, gone: 12, left: 580 }, '手機斷線', 'stop', 'away* stop'],
    ['手機還連著，但沒有資料', { ...base, state: 'lost', phone: { ...PHONE, kbps: 0 } }, '收不到手機畫面', 'stop', 'away* stop'],
    ['按了停止', { ...base, state: 'ending', phone: null, left: 100 }, '手機已停止', 'rest', 'stopnow*'],
    ['暫離', { ...base, state: 'away' }, '暫離中', 'rest', 'back* stop'],
    ['Twitch 收不到', { ...base, state: 'twitch', out: 'error' }, '無法連到 Twitch', 'stop', 'stop*'],
    ['選了 OBS，但還沒設定電腦', { ...OBS, air: 'off', state: 'obs0', agent: null, pc: false, phone: null }, '還沒有設定電腦', 'idle', 'setobs* relay'],
    ['OBS 還沒連上', { ...OBS, air: 'off', state: 'obs0', agent: null, obs: null }, 'OBS 還沒連上', 'idle', 'setobs* start-'],
    ['手機連上了，OBS 還沒連上：不能說 OBS 也連上了', { ...OBS, air: 'off', state: 'ready', agent: null, obs: null }, 'OBS 還沒連上', 'idle', 'setobs* start-'],
    ['OBS 收得到手機的畫面，只有控制頁沒連上', { ...OBS, air: 'off', state: 'ready', agent: null }, '控制頁沒有連上', 'idle', 'mend* start-'],
    ['控制頁沒連上，手機也沒有聲音：先說聲音', { ...OBS, air: 'off', state: 'ready', agent: null, phone: { ...PHONE, tracks: ['H264'], ok: false, wrong: 'mute' } }, '沒有收到聲音', 'care', 'start*-'],
    ['OBS 準備好了', { ...OBS, air: 'off', state: 'ready', agent: { ...AGENT, scene: 'open' } }, '準備好了', 'idle', 'start*'],
    ['手機送 H.265，有 OBS 可以重新編碼', { ...OBS, air: 'off', state: 'ready', phone: { ...PHONE, tracks: ['H265', 'MPEG-4 Audio'] }, agent: { ...AGENT, scene: 'open' } }, '準備好了', 'idle', 'start*'],
    ['手機送 H.265，只用手機播', { ...base, air: 'off', state: 'ready', phone: { ...PHONE, tracks: ['H265', 'MPEG-4 Audio'], ok: false, wrong: 'codec' } }, '影像格式不符', 'care', 'start*-'],
    ['手機沒有聲音', { ...OBS, air: 'off', state: 'ready', phone: { ...PHONE, tracks: ['H265'], ok: false, wrong: 'mute' } }, '沒有收到聲音', 'care', 'start*-'],
    ['OBS 還沒拿到畫面', { ...OBS, air: 'off', state: 'ready', agent: { ...AGENT, scene: 'open' }, obs: null }, 'OBS 正在接收畫面', 'idle', 'start*'],
    ['OBS 沒有准許開播', { ...OBS, air: 'off', state: 'ready', agent: { ...AGENT, full: false } }, '請從電腦開始', 'idle', 'start*-'],
    ['OBS 還在開場畫面', { ...OBS, agent: { ...AGENT, scene: 'open' } }, '直播順暢', 'go', 'scene* stop'],
    ['手機回來了，OBS 還在接', { ...OBS, state: 'join', agent: { ...AGENT, scene: 'brb' }, obs: null }, 'OBS 正在接收畫面', 'care', 'away* stop'],
    ['OBS 一直接不到畫面', { ...OBS, state: 'nopull', agent: { ...AGENT, scene: 'brb' }, obs: null }, 'OBS 收不到畫面', 'stop', 'solo* stop'],
    ['OBS 自己在播，手機這一場還沒連過', { ...OBS, state: 'absent', phone: null, obs: null, gone: 90_000 }, '手機還沒連上', 'rest', 'away* stop'],
    ['看不到 OBS', { ...OBS, state: 'noobs', agent: null, obs: null }, 'OBS 沒有回應', 'care', 'solo* stop-'],
    ['看不到 OBS 的狀態，但是它還在收手機的畫面', { ...OBS, state: 'noobs', agent: null }, '控制頁沒有連上', 'care', 'mend* solo stop-'],
    ['電腦打不開 Twitch：還沒設定', { ...VIA, ...REST, pc: false, agent: null, state: 'obs0' }, '還沒有設定電腦', 'idle', 'setobs* relay'],
    ['電腦打不開 Twitch：連著的是以前的設定，沒有送回來用的網址', { ...VIA, ...REST, pc: false }, '還沒有設定電腦', 'idle', 'setobs* relay'],
    ['電腦打不開 Twitch：還沒試播', { ...VIA, ...REST, tried: false, phone: null, agent: null, state: 'obs0' }, '先試播一次', 'idle', 'trial*'],
    ['電腦打不開 Twitch：試播，OBS 還沒串流', { ...VIA, ...REST, air: 'trial', state: 'trial' }, '試播中', 'rest', 'tried*- untrial'],
    ['電腦打不開 Twitch：試播，OBS 的網址貼錯', { ...VIA, ...REST, air: 'trial', state: 'trial', refused: 'badcode' }, '有裝置連不上', 'care', 'tried*- untrial'],
    ['電腦打不開 Twitch：試播，還在測線路', { ...VIA, air: 'trial', state: 'trial', prog: { ...PROG, line: { ...GOOD, secs: 20 } } }, '試播中', 'rest', 'tried* untrial'],
    ['電腦打不開 Twitch：試播，都通了', { ...VIA, air: 'trial', state: 'trial', line: GOOD, prog: { ...PROG, line: GOOD } }, '試播成功', 'go', 'tried* untrial'],
    ['電腦打不開 Twitch：控制頁連不上，試播還是可以完成', { ...VIA, air: 'trial', state: 'trial', agent: null }, '試播中', 'rest', 'tried* mend untrial'],
    ['電腦打不開 Twitch：準備好了', { ...VIA, ...REST }, '準備好了', 'idle', 'start*'],
    ['電腦打不開 Twitch：手機還沒連上', { ...VIA, ...REST, phone: null, state: 'nophone' }, '手機還沒連上', 'idle', 'setph* start-'],
    ['電腦打不開 Twitch：OBS 開始送了，馬上自動開播', { ...VIA, ...REST, prog: PROG, agent: AGENT, phone: null, state: 'nophone' }, '直播即將開始', 'go', 'start*-'],
    ['電腦打不開 Twitch：OBS 開始送了，沒有自動開播', { ...VIA, ...REST, prog: PROG, agent: AGENT, auto: false }, 'OBS 的畫面已連上', 'idle', 'start*'],
    ['電腦打不開 Twitch：OBS 說在串流，這裡沒收到', { ...VIA, ...REST, agent: AGENT, state: 'astray' }, '收不到 OBS 的畫面', 'care', 'setobs* start-'],
    ['電腦打不開 Twitch：不能從這裡開始', { ...VIA, ...REST, agent: { ...AGENT, streaming: false, full: false } }, '請從電腦開始', 'idle', 'start*-'],
    ['電腦打不開 Twitch：直播順暢', VIA, '直播順暢', 'go', 'away* stop'],
    ['電腦打不開 Twitch：看不到控制頁，直播沒事', { ...VIA, agent: null }, '控制頁沒有連上', 'care', 'away* mend stop'],
    ['電腦打不開 Twitch：看不到控制頁，人正在暫離', { ...VIA, state: 'away', agent: null }, '暫離中', 'rest', 'back* mend stop'],
    ['電腦打不開 Twitch：看不到控制頁，手機斷線了', { ...VIA, state: 'lost', phone: null, gone: 12, agent: null }, '手機斷線', 'stop', 'away* stop'],
    ['電腦打不開 Twitch：還沒開播，看不到控制頁', { ...VIA, ...REST, agent: null, state: 'obs0' }, '控制頁沒有連上', 'idle', 'mend* start-'],
    ['電腦一直斷線，現在是通的', { ...VIA, drops: 3 }, 'OBS 一直斷線', 'care', 'away* solo stop'],
    ['電腦一直斷線，OBS 自己送到 Twitch 的也一樣', { ...OBS, drops: 28 }, 'OBS 一直斷線', 'care', 'away* solo stop'],
    ['電腦一直斷線，正在重新接收畫面', { ...VIA, state: 'join', drops: 5, agent: { ...AGENT, scene: 'brb' }, obs: null }, 'OBS 正在接收畫面', 'care', 'away* solo stop'],
    ['電腦一直斷線，看不到控制頁', { ...VIA, drops: 5, agent: null }, 'OBS 一直斷線', 'care', 'away* solo stop'],
    ['電腦只斷過兩次', { ...VIA, drops: 2 }, '直播順暢', 'go', 'away* stop'],
    ['電腦斷過線，但現在是手機的訊號不好', { ...VIA, state: 'low', drops: 5 }, '訊號變弱', 'care', 'away* stop'],
    ['電腦斷過線，人正在暫離', { ...VIA, state: 'away', drops: 5 }, '暫離中', 'rest', 'back* stop'],
    ['電腦斷過線，已經改用手機', { ...base, solo: 'via', drops: 5 }, '直播順暢', 'go', 'away* stop'],
    ['電腦打不開 Twitch：OBS 的畫面在播，手機還沒連過', { ...VIA, state: 'absent', phone: null, obs: null }, '手機還沒連上', 'rest', 'away* stop'],
    ['電腦打不開 Twitch：手機斷線', { ...VIA, state: 'lost', phone: null, gone: 12, agent: { ...AGENT, scene: 'brb' } }, '手機斷線', 'stop', 'away* stop'],
    ['電腦打不開 Twitch：OBS 斷線', { ...VIA, state: 'noprog', prog: null, left: 590 }, 'OBS 斷線', 'stop', 'solo* again stop'],
    ['電腦打不開 Twitch：整台不見了', { ...VIA, state: 'noprog', prog: null, agent: null, left: 590 }, 'OBS 斷線', 'stop', 'solo* stop'],
    ['電腦打不開 Twitch：格式不對', { ...VIA, state: 'badprog', prog: { ...PROG, tracks: ['H265'], ok: false, wrong: 'codec' } }, 'OBS 的格式不符', 'stop', 'solo* stop'],
    ['電腦打不開 Twitch：OBS 停了，看不到控制頁', { ...VIA, state: 'ending', prog: null, agent: null, left: 100 }, 'OBS 已停止串流', 'rest', 'stopnow*'],
    ['先改用手機播，電腦還沒回來', { ...base, solo: 'via' }, '直播順暢', 'go', 'away* stop'],
    ['先改用手機播，電腦回來了', { ...base, solo: 'via', agent: { ...AGENT, streaming: false } }, '直播順暢', 'go', 'away* pc stop'],
    ['先改用手機播，OBS 的畫面回來了', { ...base, solo: 'via', prog: PROG }, '直播順暢', 'go', 'away* pc stop']];
  for (const [name, s, title, tone, acts] of rows) {
    const m = look(s, said.tw.ios);
    assert.deepEqual([m.title, m.tone, m.acts.map(a => a.act + (a.main ? '*' : '') + (a.off ? '-' : '')).join(' ')], [title, tone, acts], name);
  }
  const m = look(base, said.tw.ios, 42);
  assert.deepEqual([m.key, m.acts.every(a => a.off), m.sub.includes('42 秒前')], ['stale', true, true]);
  assert.equal(look(null, said.tw.ios).key, 'loading');
  const barred = reason => look({ ...base, air: 'off', state: 'ready', block: 'barred', reason, phone: null }, said.tw.ios).sub;
  assert.ok(barred('請先跟我聯絡').endsWith('管理員的說明：請先跟我聯絡') && !barred('').includes('說明'), barred(''));
  const gone = left => look({ ...VIA, state: 'noprog', prog: null, left }, said.tw.ios).sub;
  assert.ok(gone(590).endsWith('如果 9 分 50 秒內沒有恢復，直播就會自動結束。') && gone(null).endsWith('或先改用手機直播。'), gone(590));
  assert.ok(look({ ...VIA, drops: 4 }, said.tw.ios).sub.startsWith('最近 10 分鐘，電腦和中繼站之間的連線斷了 4 次，') && look({ ...VIA, drops: 4 }, said.cn.ios).sub.startsWith('最近 10 分钟，电脑和中转站之间的连接断了 4 次，'));
  const solo = more => look({ ...base, solo: 'via', ...more }, said.tw.ios).sub;
  assert.ok(solo().includes('電腦恢復之後') && solo({ prog: PROG }).includes('電腦已經連上了'));
  assert.deepEqual(look(VIA, said.tw.ios).stops.map(x => x.name), ['手機', '中繼站', 'OBS', '中繼站', 'Twitch']);
  // 路線：每一站和每一段的狀態（站 | 段）。現場只看圖就要知道是哪裡出問題
  const road = (s, stale) => { const m = look(s, said.tw.ios, stale); return `${m.stops.map(x => x.s).join(' ')} | ${m.legs.join(' ')}`; };
  for (const [name, s, want] of [
    ['還沒開始', { ...OBS, ...REST, agent: null, phone: null, obs: null, state: 'obs0' }, 'off ok off off | off off off'], ['直播順暢', base, 'ok ok ok | ok ok'], ['訊號變弱', { ...base, state: 'low' }, 'weak weak ok | weak ok'],
    ['手機斷線，觀眾看到馬上回來', { ...base, state: 'lost', phone: null, gone: 12 }, 'down ok ok | down ok'], ['Twitch 收不到', { ...base, state: 'twitch', out: 'error' }, 'ok ok down | ok down'],
    ['手機還沒連上，OBS 自己在播', { ...OBS, state: 'absent', phone: null, obs: null }, 'off ok ok ok | off ok ok'],
    ['OBS 沒有回應，可能還在播', { ...OBS, state: 'noobs', agent: null, obs: null }, 'ok ok weak weak | ok weak weak'], ['控制頁沒連上，OBS 還在收畫面', { ...OBS, state: 'noobs', agent: null }, 'ok ok weak weak | ok ok weak'], ['送回中繼站，控制頁沒連上', { ...VIA, agent: null }, 'ok ok weak ok ok | ok ok ok ok'], ['手機連上了，還沒開始', { ...base, air: 'off', state: 'ready', out: 'idle' }, 'ok ok off | ok off'],
    ['送回中繼站，都正常', VIA, 'ok ok ok ok ok | ok ok ok ok'], ['送回中繼站，電腦一直斷線', { ...VIA, drops: 3 }, 'ok ok weak weak ok | ok weak weak ok'], ['OBS 自己送到 Twitch，電腦一直斷線', { ...OBS, drops: 3 }, 'ok ok weak ok | ok weak ok'], ['送回中繼站，OBS 斷線', { ...VIA, state: 'noprog', prog: null }, 'ok ok ok ok ok | ok ok down ok'],
    ['試播送出去了', { ...base, air: 'trial', state: 'trial' }, 'ok ok ok | ok ok'], ['試播還沒連上', { ...base, air: 'trial', state: 'trial', phone: null, out: 'idle' }, 'off ok off | off off']]) assert.equal(road(s), want, name);
  assert.equal(road(base, 42), 'weak weak weak | weak weak');          // 很久沒有收到消息：都不能當作正常
  // OBS 那一站：收得到畫面、只有控制頁沒連上的話，不能說 OBS 沒有回應（使用者會以為電腦出了問題）
  const obs = s => look(s, said.tw.ios).stops[2].val;
  assert.deepEqual([VIA, { ...VIA, agent: null }, { ...OBS, state: 'noobs', agent: null }, { ...OBS, state: 'noobs', agent: null, obs: null }, { ...OBS, air: 'off', state: 'obs0', agent: null, obs: null }].map(obs), ['實況畫面', '狀態不明', '狀態不明', '沒有回應', '尚未連線']);
  const box = s => checks({ ...VIA, air: 'trial', state: 'trial', ...s }, said.tw.ios).find(c => c.id === 'obs');
  assert.deepEqual([box({}), box({ agent: null }), box({ agent: null, obs: null, prog: null })].map(c => [c.mark, c.title, c.loose]), [['ok', 'OBS 已連上', true], ['bad', '控制頁沒有連上', true], ['', 'OBS', true]]);
  // 暫離：觀眾看到的是 OBS 的「暫離」場景，還是中繼站的圖片
  const rest = s => look({ ...VIA, state: 'away', ...s }, said.tw.ios).sub;
  assert.deepEqual([rest({ agent: { ...AGENT, scene: 'away' } }), rest({ agent: null }).includes('控制頁沒有連上'), rest({}).includes('確認「暫離畫面」選了哪個場景')], [tw.via.away[1], true, true]);
  // 晚幾秒看到。3＋1.5＋1.5 秒是 12/27 一位使用者真的在用的，同一時間觀眾看到的畫面晚 10 秒
  const REAL = { ...VIA, obs: { ...VIA.obs, wait: 1500 }, prog: { ...PROG, wait: 1500 } }, sub = s => look(s, said.tw.ios).sub;
  assert.deepEqual(behind(REAL), { secs: 10, parts: [['phone', 3], ['obs', 1.5], ['prog', 1.5], ['seen', 4]] });
  assert.deepEqual([behind(base).secs, behind({ ...OBS, obs: { ...OBS.obs, wait: 500 } }).secs, behind({ ...REAL, phone: { ...PHONE, wait: 1000 } }).secs], [7, 8, 8]);
  for (const s of [{ ...REAL, air: 'off' }, { ...REAL, phone: null }, { ...REAL, obs: null }, { ...REAL, prog: null }, { ...base, phone: { ...PHONE, kind: 'rtmps', wait: null } }]) assert.equal(behind(s), null);      // 缺了哪一段，就不亂猜
  assert.ok([[REAL, 10], [{ ...REAL, agent: null }, 10], [base, 7]].every(([s, n]) => sub(s).endsWith(`。畫面大約比現場晚 ${n} 秒。`)));
  assert.ok(![{ ...REAL, state: 'low' }, { ...REAL, state: 'away' }, { ...REAL, drops: 9 }, { ...REAL, phone: { ...PHONE, wait: null } }].some(s => sub(s).includes('比現場晚')));
  // 網路在排隊：封包走的時間比緩衝久，就照那個算。還在緩衝裡的，畫面沒有比較晚，只是訊號弱
  const slow = (rtt, s = base) => ({ ...s, state: 'low', phone: { ...PHONE, kbps: 900, rtt } });
  assert.deepEqual(behind(slow(39_357)), { secs: 43, parts: [['phone', 39.4], ['seen', 4]] });
  assert.deepEqual(behind(slow(12_400, REAL)), { secs: 19, parts: [['phone', 12.4], ['obs', 1.5], ['prog', 1.5], ['seen', 4]] });
  assert.ok(sub(slow(12_400)).includes('觀眾看到的大約比現場晚 16 秒。') && look(slow(12_400), said.cn.ios).sub.includes('大约比现场晚 16 秒。'));
  assert.deepEqual([slow(2900), slow(3000), slow(3001), { ...slow(12_400), phone: { ...PHONE, wait: null, rtt: 12_400 } }, { ...slow(12_400), state: 'lost' }].map(s => look(s, said.tw.ios).title), ['訊號變弱', '訊號變弱', '畫面延遲變長', '訊號變弱', '收不到手機畫面']);
  const prog = s => checks({ ...VIA, air: 'trial', state: 'trial', ...s }, said.tw.ios).find(c => c.id === 'prog');
  assert.deepEqual([prog({ prog: null, agent: { ...AGENT, streaming: false } }).sub, prog({ prog: null }).sub.startsWith('OBS 已經開始串流')], ['請到電腦的 OBS 按「開始串流」', true]);
  assert.equal(prog({ prog: { ...PROG, line: { secs: 60, good: false, slow: true, kbps: 1500 } } }).sub, '速度只有 1.5 Mbps。請改用網路線，或在 OBS 把位元率調低到 2,500 Kbps，再測試一次。');
  const nokey = s => look({ ...s, ...REST, block: 'notarget' }, said.tw.ios).sub.includes('請到「設定」改成「手機搭配電腦的 OBS」');
  assert.deepEqual([nokey(VIA), nokey(base)], [true, false]);            // 電腦打得開 Twitch 的人選錯了，要知道怎麼改
  const untold = { ...base, air: 'off', state: 'ready', phone: null }, wrongly = { ...base, state: 'codec', phone: { ...PHONE, tracks: ['H265', 'MPEG-4 Audio'], ok: false, wrong: 'codec' } };
  assert.equal(look(untold, said.tw.ios).sub, '到 Moblin 按「開實況」，過幾秒觀眾就能看到你的畫面。');
  assert.equal(look(untold, said.tw.and).sub, '到直播 App 按下開始，過幾秒觀眾就能看到你的畫面。');
  assert.equal(look(wrongly, said.tw.and).sub, '直播到 Twitch 需要使用 H.264。請先在直播 App 按下停止，到影片設定把格式（Format 或 Codec）改成 H.264，最後再按下開始。');
  const away = (refused, words = said.tw.ios) => checks({ ...base, air: 'trial', state: 'trial', phone: null, refused }, words)[0];
  assert.deepEqual([away(null).mark, away(null).sub, away('nopass').mark, away('nopass').title], ['', '等待手機連線', 'bad', '手機設定需要調整']);
  assert.match(away('nopass').sub, /請把 Moblin 更新到最新版再匯入一次，或到「.*SRT\(LA\)」最下面，把「實作方式」改成「官方」。$/);      // 它自家的 SRT 不會送 passphrase
  assert.match(away('nopass', said.tw.and).sub, /請重新匯入設定，或把 Passphrase 填到 App 裡。$/);
  const line = (kbps, good, phone = {}) => checks({ ...base, air: 'trial', state: 'trial', phone: { ...PHONE, ...phone }, line: { secs: 60, good, slow: kbps < 2250, kbps } }, said.tw.ios).find(c => c.id === 'line');
  assert.deepEqual(line(4900, true), { id: 'line', mark: 'ok', title: '網路穩定', sub: '網路延遲 40 毫秒，掉包 0.4%', loose: true });
  assert.deepEqual(line(2500, true), { id: 'line', mark: 'ok', title: '網路穩定', sub: '速度 2.5 Mbps，可以直播，但畫面不會太清楚', loose: true });
  assert.equal(line(2500, true, { tracks: ['H265', 'MPEG-4 Audio'] }).sub, '網路延遲 40 毫秒，掉包 0.4%');          // H.265 用比較少的流量，2.5 Mbps 就夠清楚
  assert.deepEqual(line(1800, false), { id: 'line', mark: 'bad', title: '網路不穩定', sub: '速度只有 1.8 Mbps。請在 Moblin 把位元率調低到 2,500 kbps，或換個地方，再測試一次。', loose: true });
  const nets = list => checks({ ...base, air: 'trial', state: 'trial', phone: { ...PHONE, nets: list } }, said.tw.ios)[0];
  assert.deepEqual([null, [3100, 1900], [5000]].map(x => nets(x).sub), ['1080p、5.0 Mbps', '1080p、5.0 Mbps、2 個網路', '1080p、5.0 Mbps。目前只用到一個網路，請確認行動數據和 Wi-Fi 都已經打開']);
  assert.equal(nets([5000]).mark, 'ok');               // 只有一個網路也可以播
  assert.equal(line(4900, false, { rtt: 350, loss: 12 }).sub, '網路延遲 350 毫秒，掉包 12%。請在 Moblin 把位元率調低到 2,500 kbps，或換個地方，再測試一次。');
  return `${rows.length} 種`;
});

await test('所有組合都有字、有按鈕，沒有漏填的空格', () => {
  let seed = 7;
  const pick = list => { seed = Math.imul(seed, 1103515245) + 12345 >>> 0; return list[(seed >>> 8) % list.length]; };      // 每次跑都一樣
  const known = new Set(Object.keys(tw.act)), legs = new Set(['ok', 'weak', 'off', 'down']), seen = new Set();
  for (let i = 0; i < 60_000; i++) {
    const mode = pick(['relay', 'obs', 'via']), air = pick(mode === 'obs' ? ['off', 'on'] : ['off', 'trial', 'on']);
    const s = { ...base, mode, air, since: air === 'on' ? 6000 : null, auto: pick([true, false]), tried: pick([true, false]), hold: pick([true, false]), solo: mode === 'relay' ? pick([null, 'obs', 'via']) : null, backup: pick([true, false]),
      state: air === 'trial' ? 'trial' : air === 'off' ? pick({ relay: ['ready'], obs: ['ready', 'obs0', 'nophone'], via: ['ready', 'obs0', 'nophone', 'astray'] }[mode])
        : pick(['ok', 'low', 'lost', 'away', 'codec', 'mute', 'frozen', ...{ relay: ['ending', 'twitch'], obs: ['noobs', 'join', 'nopull', 'absent'], via: ['ending', 'twitch', 'join', 'nopull', 'noprog', 'badprog', 'absent'] }[mode]]),
      phone: pick([null, PHONE, { ...PHONE, tracks: [], ok: false, size: null }, mode === 'relay' ? { ...PHONE, tracks: ['H265', 'MPEG-4 Audio'], ok: false, wrong: 'codec' } : { ...PHONE, tracks: ['H265', 'MPEG-4 Audio'] },
        { ...PHONE, tracks: ['H264'], ok: false, wrong: 'mute' }, { ...PHONE, kind: 'rtmps', rtt: null, loss: null, lost: null }, { ...PHONE, kbps: 300, rtt: 900, loss: 22 }, { ...PHONE, kbps: 900, rtt: 12_400 }]),
      drops: pick([undefined, 0, 2, 3, 28]), refused: pick([null, null, 'nopass', 'bonded', 'badcode']), reason: pick(['', '請先跟我聯絡']), pc: mode === 'relay' || pick([true, true, false]), gone: pick([null, 5, 4000]), left: pick([null, 0, 599]), out: mode === 'obs' ? null : pick(['idle', 'forwarding', 'error']), block: pick([null, null, null, 'paused', 'barred', 'quota', ...(mode === 'obs' ? [] : ['notarget'])]),
      line: pick([null, { secs: 5, good: false, slow: true, kbps: 700 }, { secs: 60, good: true, slow: false, kbps: 5000 }, { secs: 60, good: true, slow: false, kbps: 2500 }, { secs: 60, good: false, slow: true, kbps: 1800 }, { secs: 60, good: false, slow: false, kbps: 4800 }]), obs: pick([null, { rtt: null, resent: null }, { rtt: 30, resent: 1.5 }]),
      prog: mode === 'obs' ? null : pick([null, PROG, { ...PROG, line: GOOD }, { ...PROG, line: { ...GOOD, secs: 5 } }, { ...PROG, rtt: 400, loss: 15, line: { ...GOOD, good: false } }, { ...PROG, tracks: [], ok: false, size: null }, { ...PROG, tracks: ['H265'], ok: false, wrong: 'codec' }]),
      agent: mode !== 'relay' || pick([true, false]) ? pick([null, ...['open', 'live', 'low', 'brb', 'away', 'end', ''].map(scene => ({ scene, streaming: pick([true, false]), full: pick([true, false]) }))]) : null };
    for (const T of [said.tw.ios, said.tw.and, said.cn.ios, said.cn.and]) {
      const m = look(s, T, pick([0, 0, 0, 25])), list = checks(s, T);
      const words = [m.title, m.sub, ...m.stops.flatMap(x => [x.name, x.val]), ...list.flatMap(c => [c.title, c.sub || (c.mark === 'ok' ? c.title : '')])];
      const where = () => `${JSON.stringify(s)}\n${JSON.stringify(m)}\n${JSON.stringify(list)}`;
      assert.ok(words.every(w => typeof w === 'string' && w && !/undefined|null|NaN|\{/.test(w)), where());
      assert.ok(m.acts.length && m.acts.filter(a => a.main).length === 1 && m.acts.every(a => known.has(a.act)), where());
      assert.ok(m.legs.length === m.stops.length - 1 && [...m.legs, ...m.stops.map(x => x.s)].every(l => legs.has(l)) && ['go', 'care', 'stop', 'rest', 'idle'].includes(m.tone), where());
      assert.notEqual(m.title, T.both.loading[0], where());
      seen.add(m.key);
    }
  }
  return `${seen.size} 種看板`;
});

await test('時間軸的每一種事', () => {
  for (const T of [said.tw.ios, said.tw.and, said.cn.ios, said.cn.and]) {
    for (const kind of Object.keys(T.ev)) {
      for (const by of [undefined, ...(typeof T.ev[kind] === 'object' ? Object.keys(T.ev[kind]) : [])]) {
        const { what } = happened({ at: 100, to: 160, kind, n: 3, secs: 75, info: { by, word: '!start', why: 'nophone', secs: 12 } }, T, 1000);
        assert.ok(what && !/undefined|\{|\[object/.test(what), `${kind}：${what}`);
      }
    }
  }
  assert.equal(happened({ at: 100, to: 100, kind: 'order', n: 1, secs: 0, info: { word: '!start', why: 'nophone' } }, tw, 1000).what, '聊天室輸入了 !start，但是沒有執行：手機還沒連上');
  const said1 = (kind, info) => happened({ at: 100, to: 100, kind, n: 1, secs: 0, info }, tw, 1000).what;
  assert.deepEqual(['chat', 'me', undefined].map(by => said1('rewire', { by })), ['聊天室輸入了 !f，重新連接畫面', '你重新連接了畫面', '你重新連接了畫面']);      // 以前的紀錄沒有寫是誰
  assert.equal(said1('away', { by: 'chat' }), '聊天室輸入了 !brb，暫時離開');
  assert.ok(said1('away', { by: 'chat', card: 'noobs' }).startsWith('聊天室輸入了 !brb，暫時離開。OBS 沒有切換場景：控制頁沒有連上，'));
  assert.equal(happened({ at: 100, to: 175, kind: 'late', n: 3, secs: 45, info: { secs: 12 } }, tw, 1000).what, '手機的畫面晚了 12 秒才傳到，已讓手機重新連線 3 次');      // 已經寫了晚幾秒，再加「共 45 秒」會看不懂是什麼的時間
  assert.deepEqual(happened({ at: 100, to: 175, kind: 'weak', n: 4, secs: 80, info: {} }, tw, 180), { what: '訊號不穩 4 次，共 1 分 20 秒', ago: '剛剛' });
});

// ── 浮層 ──

const { words, headline, gone } = await load('words.js');

await test('浮層上的字', () => {
  const at = Date.UTC(2027, 1, 3, 13, 5), say = (name, data, opt = {}, lang = 'tw') => words({ name, data, opt }, lang, at);
  assert.equal(say('weather', { temp: 28.6, code: 0, day: true, city: '台北' }, { unit: 'c' }), '台北 29°C ☀️ 晴');
  assert.equal(say('weather', { temp: 28.6, code: 0, day: false, city: '曼谷' }, { unit: 'f' }, 'cn'), '曼谷 83°F 🌙 晴');
  assert.equal(say('weather', { temp: 3, code: 1234, day: true, city: '' }, { unit: 'c' }), '3°C');
  assert.equal(say('clock', {}, { zone: 'Asia/Taipei' }), '2/3（三）21:05');
  assert.equal(say('clock', {}, { zone: 'Asia/Bangkok' }), '2/3（三）20:05');
  assert.equal(say('status', { kbps: 5000, rtt: 40 }), '↑ 5.0 Mbps　延遲 40 ms');
  assert.equal(say('status', { kbps: 700, rtt: null }), '↑ 0.7 Mbps');
  assert.equal(say('speed', { kmh: 4.7, km: 3.24 }, { unit: 'km', reset: 'day' }), '4.7 km/h　今天 3.2 公里');
  assert.equal(say('speed', { kmh: 48.2, km: 3.24 }, { unit: 'mi', reset: 'live' }), '30 mph　這一場 2.0 英里');
  assert.equal(say('text', { text: '<b>x</b>' }), '<b>x</b>');
  assert.deepEqual([say('alert', { kind: 'follow', who: 'Bob' }), say('alert', { kind: 'follow', who: 'Bob' }, {}, 'cn')], ['💜 Bob 追隨了！', '💜 Bob 关注了！']);
  assert.deepEqual([headline('away', { away: '' }, 'tw'), headline('end', { end: '晚安' }, 'cn'), headline('brb', {}, 'cn')], ['暫時離開，馬上回來', '晚安', '马上回来']);
  assert.deepEqual([gone(65, 'tw'), gone(3725, 'cn')], ['已離開 01:05', '已离开 1:02:05']);
});

await test('版本是標準的格式，管理頁寫的上限跟防火牆一樣', () => {
  const version = read(join(ROOT, 'app/relay/__init__.py')).match(/__version__ = '([^']+)'/)[1];
  assert.match(version, /^\d+\.\d+\.\d+$/);
  const rates = [...read(join(ROOT, 'guard/guard.nft')).matchAll(/limit rate over (\d+) mbytes\/second/g)].map(m => Math.round(m[1] * 1024 * 1024 * 8 / 1e6));
  const cap = Number(read(join(ROOT, 'app/relay/store.py')).match(/cap_mbps INTEGER NOT NULL DEFAULT (\d+)/)[1]);
  assert.deepEqual(rates, [cap, cap], '進和出各一條');
  return `v${version}`;
});

await test('功能的選項跟後端一致', () => {
  const text = read(join(ROOT, 'app/relay/features.py')), wrong = [];
  for (const [, name, opts] of text.matchAll(/^ {4}'(\w+)': \((?:True|False), '\w+', \{(.*?)\}\)/gm)) {
    const mine = tw.mod[name];
    if (!mine) { wrong.push(name); continue; }
    for (const [, k, list] of opts.matchAll(/'(\w+)': (\([^)]*\)|\w+(?:\([^)]*\))?)/g)) {
      if (!mine[2][k]) wrong.push(`${name}.${k}`);
      else if (list.startsWith('(')) {
        const values = list.slice(1, -1).split(',').map(v => v.trim().replace(/'/g, '')).filter(Boolean).sort();
        if (values.join() !== Object.keys(mine[2][k][1]).sort().join()) wrong.push(`${name}.${k}：${values}`);
      }
    }
  }
  assert.deepEqual(wrong, []);
  assert.deepEqual(Object.keys(tw.mod[`clock`][2].zone[1]).sort(), [...text.matchAll(/'(Asia\/\w+)': \d/g)].map(m => m[1]).sort());
});

await test('四個 App 的匯入連結', async () => {
  const { importing: made, paced, quality, WAITS } = await load('apps.js'), { qr } = await load('qr.js'), importing = (app, given, q, two = false, names = tw.streams, own = false) => made(app, given, q, two, names, own);
  const srt = { url: 'srt://ab12cd34.in.example.test:8891', streamid: 'publish:live/ab12cd34:p1234567:' + 'x'.repeat(32), passphrase: 'a+b&c=d e'.padEnd(32, '-'), latency: 3000 };
  const read = link => Object.fromEntries(link.slice(link.indexOf('?') + 1).split('&').map(x => x.split('=')).map(([k, v]) => [k, decodeURIComponent(v)]));
  const conn = { 'conn[][url]': srt.url, 'conn[][name]': 'IRL', 'conn[][overwrite]': 'on', 'conn[][mode]': 'va', 'conn[][srtmode]': 'c', 'conn[][srtlatency]': '3000', 'conn[][srtpass]': srt.passphrase, 'conn[][srtstreamid]': srt.streamid };
  const enc = { 'enc[vid][res]': '1920x1080', 'enc[vid][fps]': '30', 'enc[vid][bitrate]': '5000', 'enc[vid][format]': 'avc', 'enc[vid][keyframe]': '2', 'enc[vid][adaptiveBitrate]': '4', 'enc[aud][bitrate]': '128', 'enc[aud][channels]': '2', 'enc[aud][samples]': '48000' };
  const given = { srt, bond: 'srtla://ab12cd34.in.example.test:8892', web: 'https://live.example.test/m#' + 'y'.repeat(43), backup: null }, usual = quality('30', 'avc'), most = quality('60', 'hevc');
  assert.deepEqual([usual, most, quality('60', 'avc').kbps, quality('30', 'hevc').kbps], [
    { fps: '30', format: 'avc', codec: 'H.264', kbps: 5000, obs: 4500, gb: '2.3', both: '4.4' }, { fps: '60', format: 'hevc', codec: 'H.265', kbps: 4200, obs: 6000, gb: '1.9', both: '4.7' }, 6000, 3500]);
  assert.deepEqual(read(importing('irlpro', given, usual)), { ...conn, ...enc });
  assert.deepEqual(read(importing('larix', given, usual)), { ...conn, ...enc, 'enc[vid][adaptiveBitrate]': '3' });
  assert.deepEqual(read(importing('larix', given, most)), { ...conn, ...enc, 'enc[vid][fps]': '60', 'enc[vid][bitrate]': '4200', 'enc[vid][format]': 'hevc', 'enc[vid][adaptiveBitrate]': '3' });
  assert.deepEqual(read(importing('iw', given, usual)), { connectionName: 'IRL', destination: `${srt.url}?streamid=${srt.streamid}`, srtLatency: '3000', srtPassphrase: srt.passphrase });
  assert.deepEqual(['irlpro', 'larix', 'iw', 'ios'].map(a => importing(a, given, usual).split('?')[0]), ['larix://set/v1/', 'larix://set/v1/', 'irlwhatever://settings', 'moblin://']);
  assert.equal(read(importing('iw', given, usual, true)).destination, `${given.bond}?streamid=${srt.streamid}`);          // 同時用兩個網路：App 看到 srtla:// 就會自己分
  const moblin = (more, ...rest) => JSON.parse(decodeURIComponent(importing('ios', { ...given, ...more }, ...rest).slice('moblin://?'.length)));
  const audio = { codec: 'AAC', bitrate: 128000 }, video = { codec: 'H.264/AVC', resolution: '1920x1080', fps: 30, bitrate: 5000000, maxKeyFrameInterval: 2 }, at = url => `${url}?streamid=${srt.streamid}&passphrase=${srt.passphrase}`;
  assert.deepEqual(moblin({}, usual), {
    streams: [{ name: '我的直播', selected: true, backgroundStreaming: true, url: at(srt.url), video, audio, srt: { latency: 3000, implementation: 'Official', adaptiveBitrateEnabled: true } }],
    webBrowser: { home: given.web }, quickButtons: { buttons: [{ type: 'Browser', enabled: true, page: 1 }, { type: 'Lock screen', enabled: true, page: 1 }] } });
  // Moblin 裡已經有自己的設定：只加上串流。不切換過去，也不動瀏覽器首頁和快捷按鈕
  assert.deepEqual(moblin({}, usual, false, tw.streams, true), JSON.parse(JSON.stringify({ streams: [{ ...moblin({}, usual).streams[0], selected: undefined }] })));
  const other = moblin({ backup: 'rtmps://hk1.example.test:1936/live/ab12cd34?user=p1&pass=x' }, most, true).streams, fast = { ...video, codec: 'H.265/HEVC', fps: 60, bitrate: 4200000 };
  assert.deepEqual(other.map(s => [s.url, s.video, s.audio]), [[at(given.bond), fast, audio], ['rtmps://hk1.example.test:1936/live/ab12cd34?user=p1&pass=x', fast, audio]]);
  const slow = { ...given, backup: 'rtmps://b', srt: { ...srt, latency: 1000 } }, spoken = JSON.parse(decodeURIComponent(importing('ios', slow, usual, false, cn.streams).slice('moblin://?'.length))).streams;      // 延遲改低、用簡體的人
  assert.deepEqual([spoken.map(s => s.name), spoken[0].srt.latency, read(importing('larix', slow, usual))['conn[][srtlatency]'], read(importing('iw', slow, usual)).srtLatency], [['我的直播', '我的直播（备用）'], 1000, '1000', '1000']);
  for (const x of [tw, cn]) assert.ok(x.phone.ios.h264.includes(x.streams[0]) && x.phone.ios.lag.includes(x.streams[0]) && x.check.backup.includes(x.streams[1].match(/（(.+)）/)[1]));
  assert.deepEqual(Object.keys(WAITS), Object.keys(tw.pick.lat[1]));
  assert.equal(paced('srt://a:1?streamid=read:live/x&passphrase=p&latency=2000000', WAITS[2][1]), 'srt://a:1?streamid=read:live/x&passphrase=p&latency=1500000');
  return `QR code 最大 ${Math.max(...['irlpro', 'larix', 'iw', 'ios'].map(a => qr(importing(a, given, most, true)).size))} 格`;
});

await test('QR code 的大小和上限', async () => {
  const { qr } = await load('qr.js');
  assert.deepEqual([qr('hello').size, qr('x'.repeat(17)).size, qr('x'.repeat(18)).size, qr('x'.repeat(2953)).size, qr('x'.repeat(2954))], [21, 21, 25, 177, null]);
});

await test('瀏覽器的測試：每一項用不同的帳號名稱', () => {      // 平常分開跑看不出來，全部一起跑才會撞到
  const names = [...read(join(ROOT, 'tests/web/browser.mjs')).matchAll(/stage\('(?:user|guest)', \{ name: '(\w+)'/g)].map(([, x]) => x);
  assert.ok(names.length > 20);
  assert.deepEqual(names.filter((x, i) => names.indexOf(x) !== i), []);
});

console.log(bad ? `${bad} 項沒過` : '全部通過');
process.exit(bad ? 1 : 0);

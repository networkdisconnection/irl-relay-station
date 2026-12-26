// 浮層：OBS 或 Moblin 的瀏覽器來源開著這一頁，蓋在直播畫面上。這一頁會直接播出去，不管出什麼事都不能寫錯誤訊息。
// 網址是 /o#浮層碼。/o?only=weather#… 只畫一項；/o?only=open#…（還有 away、brb、end）是整頁的開場、暫離、馬上回來、收播。
import { api, el, renew } from './dom.js';
import { arrange, pieces } from './fit.js';
import { Link } from './link.js';
import { gone, headline, words } from './words.js';

const KEEP = 60_000;                                 // 連不上時，最後的畫面留多久
const LONG = ['text', 'alert'];                       // 自己會換行的，其他的平常都是一行
const FADES = ['status', 'speed', 'map'];            // 之後要收起來的：會變成凍住的數字和位置
const code = location.hash.slice(1), only = new URLSearchParams(location.search).get('only') || '';
const whole = ['open', 'away', 'brb', 'end'].includes(only), began = Date.now();
const chips = {}, corners = {};
let picture = null, heard = 0, skew = 0, asked = 0, order = '', dead = false, fit = 0, basis = '';

/** 中繼站送來的最新樣子。 */
function take(m) {
  if (renew(m.build)) return;
  heard = Date.now();
  skew = m.now - heard;
  picture = m;
  if (whole) remember(m);
  document.documentElement.lang = m.lang === 'cn' ? 'zh-Hans' : 'zh-Hant-TW';
  draw();
}

function draw() {
  if (whole) return title();
  if (!picture) return;
  const t = Date.now(), old = t - heard > KEEP, shown = [];
  for (const item of picture.items) {
    const { name, at, data } = item;
    if (name === 'screen' || (only && only !== name) || (old && FADES.includes(name)) || (name === 'alert' && t + skew > data.until)) continue;
    const text = ['cap', 'map'].includes(name) ? '' : words(item, picture.lang, t + skew), box = chips[name] ||= make(name);
    if (name === 'map') box.show(data);
    else if (name !== 'cap' && box.textContent !== text) box.replaceChildren(...(LONG.includes(name) ? [text] : pieces(text)));
    if (item.opt.size) box.dataset.size = item.opt.size;
    shown.push([only ? 'only' : at, name]);
  }
  if (order !== String(shown)) {                     // 開關或位置改了才重排
    order = String(shown);
    for (const [at, name] of shown) (corners[at] ||= corner(at)).append(chips[name]);
    for (const name in chips) (shown.some(x => x[1] === name) ? enter : leave)(chips[name]);
  }
  // 折行或縮小之後，要等使用者改了設定才重新算，不然通知一來一去，字會忽大忽小
  const now = String([innerWidth, innerHeight, ...picture.items.filter(i => i.name !== 'alert').flatMap(i => [i.name, i.at, i.opt.size])]);
  fit = arrange(document.body, corners, now === basis ? fit : 0);
  basis = now;
}

function corner(at) {
  const box = el('div', `at ${at}`);
  document.body.append(box);
  return box;
}

function make(name) {
  const box = el('div', LONG.includes(name) ? `chip ${name}` : 'chip');
  if (name === 'cap') captions(box);
  if (name === 'map') atlas(box);
  return box;
}

function enter(box) {
  box.hidden = false;
  box.classList.remove('off');
}

function leave(box) {
  box.classList.add('off');
  setTimeout(() => { box.hidden = box.classList.contains('off'); }, 900);
}

/** 地圖的程式有 1.7 MB，打開地圖才載入。手機的網路很差時會載不到，過一下再試；試了幾次都不行就不畫。 */
async function atlas(box) {
  let last = null, map = null;
  box.classList.add('map');
  box.show = data => {
    last = data;
    if (map) map.show(data);
  };
  for (let n = 1; n <= 4; n++) {
    try {
      const m = await (await import(`./map.js?${n}`)).open(box, code, n);              // 有的瀏覽器會記住載不到的網址，所以每次換一個
      m.show(last);
      map = m;
      return;
    } catch (e) {
      console.error(e);
      box.replaceChildren();
    }
    await new Promise(done => setTimeout(done, 5000 * n * n));
  }
  box.remove();
}

/** 字幕：Moblin 直接把文字給這一頁，不經過中繼站。它給的是最後一小段，position 是這一段從第幾個字開始。 */
function captions(box) {
  const text = el('span');
  let end = 0, cut = 0, timer;
  box.classList.add('cap');
  box.append(text);
  if (typeof moblin === 'undefined') return;         // 不是在 Moblin 裡，或沒有打開「Moblin 存取權」
  const clear = () => { cut = end; text.textContent = ''; };
  moblin.onmessage = m => {
    if (m.speechToTextClear) clear();
    if (!m.speechToText) return;
    const { position, text: words } = m.speechToText;
    if (position + words.length < cut) cut = 0;      // 重新開始辨識，從頭數
    end = position + words.length;
    text.textContent = words.slice(Math.max(0, cut - position)).trim();
    clearTimeout(timer);
    timer = setTimeout(clear, 6000);                 // 停下來不說話，字就收掉
  };
  moblin.subscribe({ speechToText: {} });
}

// ── 整頁的開場、暫離、馬上回來、收播 ──

let screen = null, page = null, since = began;       // screen：{lang, opt}。opt 是 null＝使用者關掉了這一項

/** 記在這個瀏覽器：OBS 切到這個場景時才載入的話，一開始就有正確的字。 */
function remember(m) {
  const one = m.items.find(i => i.name === 'screen');
  screen = { lang: m.lang, opt: one ? one.opt : null };
  try { localStorage.setItem('screen', JSON.stringify(screen)); } catch { /* 不給存就算了 */ }
}

function title() {
  if (!screen && Date.now() - began > 3000) screen = { lang: 'tw', opt: {} };          // 連不上，也不能讓觀眾看一片黑
  if (!screen) return;
  if (!page) {
    page = { h: el('h1'), time: el('p') };
    document.body.append(el('i'), el('i'), el('i'), el('i'), el('main', '', page.h, page.time));
  }
  document.body.classList.toggle('full', Boolean(screen.opt));
  document.body.hidden = !screen.opt;
  page.h.textContent = headline(only, screen.opt, screen.lang);
  page.time.textContent = only === 'away' ? gone(Math.floor((Date.now() - since) / 1000), screen.lang) : '';
}

if (whole) {
  try { screen = JSON.parse(localStorage.getItem('screen')); } catch { /* 沒存過 */ }
  addEventListener('obsSourceActiveChanged', e => { if (e.detail.active) { since = Date.now(); draw(); } });      // OBS 切到這個場景，從零開始算
}

// ── 連線 ──

const link = new Link('/ws/o', code, 40_000, take, why => {
  dead = why === 4001;
  if (dead && !whole) {                              // 碼作廢了：馬上收掉。整頁的畫面留著，不然觀眾會看到一片黑
    picture = { ...picture, items: [] };
    draw();
  }
  return dead || why === 4003 ? 60 : undefined;
});

function tick() {
  const t = Date.now();
  link.tick();
  if (link.tries >= 2 && !dead && t - heard > 5000 && t - asked > 5000) {              // WebSocket 被擋住的網路，改成用問的
    asked = t;
    api('/api/o', { code }).then(take, () => {});
  }
  draw();
}

if (code) {
  setInterval(tick, 1000);
  document.addEventListener('visibilitychange', draw);
  tick();
}

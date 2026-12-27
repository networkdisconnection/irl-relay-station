// 使用者的網站和管理頁共用的小工具：做元件、對話框、打 API。
// 別人填的文字一律當成文字放進去（append、textContent），不當成 HTML。
export const $ = id => document.getElementById(id);

const BUILD = import.meta.url.split('/')[4];         // 這一頁是哪一版的檔案：…/s/<記號>/dom.js

/**
 * 中繼站更新了，這一頁還是舊的：重新載入，回傳 true。有對話框開著時先不要，裡面可能有只顯示一次的連結。
 * 每一版只試一次，不然萬一拿到的還是舊的，會一直閃。
 */
export function renew(build) {
  try {
    if (!build || build === BUILD || sessionStorage.getItem('build') === build || document.querySelector('dialog[open]')) return false;
    sessionStorage.setItem('build', build);
  } catch { return false; }                          // 不給存的瀏覽器，分不出試過了沒有
  location.reload();
  return true;
}

export function el(tag, cls, ...inside) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  e.append(...inside.flat().filter(x => x != null && x !== false));
  return e;
}

export function svg(tag, attrs, parent, text) {
  const e = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (text != null) e.textContent = text;
  if (parent) parent.append(e);
  return e;
}

/** 出錯時要說什麼，由各個網站自己決定。空字串＝不用說。 */
export const say = { words: e => e.code || String(e) };

export class Problem extends Error {
  constructor(code, status = 0, more = {}) {
    super(code);
    Object.assign(this, { code, status, more });
  }
}

/** 按下去到做完之前，不能再按一次。 */
export async function busy(b, work) {
  if (b.hasAttribute('aria-busy')) return;
  b.setAttribute('aria-busy', 'true');
  try { await work(); } catch (e) { complain(e); } finally { b.removeAttribute('aria-busy'); }
}

export function complain(e) {
  if (!(e instanceof Problem)) console.error(e);
  const words = say.words(e);
  if (words) toast(words);
}

/** 慢慢捲到這裡。系統設定「減少動態效果」的人直接到。 */
export const glide = e => e.scrollIntoView({ block: 'start', behavior: matchMedia('(prefers-reduced-motion:reduce)').matches ? 'auto' : 'smooth' });

export function btn(cls, text, work) {
  const b = el('button', `btn ${cls}`.trim(), text);
  b.type = 'button';
  if (work) b.onclick = () => busy(b, work);
  return b;
}

/** 開關。change 沒有做成的話撥回去：丟出錯誤，或是回傳 false。 */
export function flip(on, change) {
  const box = el('input', 'sw');
  Object.assign(box, { type: 'checkbox', checked: on });
  box.setAttribute('role', 'switch');
  box.onchange = () => busy(box, async () => {
    let done = false;
    try { done = await change(box.checked) !== false; } finally { if (!done) box.checked = !box.checked; }
  });
  return box;
}

/** 用了幾成的那一條。只要用過，就至少畫出看得見的一小段。 */
export function meter(part, over = part >= 1) {
  const bar = el('i', over ? 'over' : '');
  bar.style.width = part > 0 ? `max(6px, ${Math.min(100, part * 100)}%)` : '0';
  return el('div', 'meter', bar);
}

let hide;
export function toast(text) {
  $('toast').textContent = text;
  clearTimeout(hide);
  hide = setTimeout(() => { $('toast').textContent = ''; }, Math.min(8000, 2200 + text.length * 70));
}

/** 對話框。buttons：[文字, 值或函式, 樣式]。回傳按了哪一個，按 Esc 是 null。 */
export function dialog(title, inside, buttons) {
  return new Promise(done => {
    const d = el('dialog'), h = el('h2', '', title), wrong = el('p', 'wrong'), acts = el('div', 'acts2');
    let answer = null;
    h.id = 'dialog-title';
    wrong.setAttribute('role', 'alert');
    d.setAttribute('aria-labelledby', h.id);
    for (const [text, value, cls = ''] of buttons) {
      acts.append(btn(cls, text, async () => {
        let v = value;
        if (typeof value === 'function') {
          wrong.textContent = '';
          try { v = await value(); } catch (e) { wrong.textContent = say.words(e); return; }
        }
        if (v === undefined) return;               // 函式沒有回傳東西：還不能關
        answer = v;
        d.close();
      }));
    }
    d.append(h, ...[inside].flat(), wrong, acts);
    d.onclose = () => { d.remove(); done(answer); };
    document.body.append(d);
    d.showModal();
  });
}

/** 問一聲再做。main 是空的：做了很難反悔的事，所以主要的按鈕是不做，要做的那一顆用紅色。 */
export const ask = ([title, text], yes, no, main = 'main') => dialog(title, el('p', '', text), main ? [[yes, true, main], [no, false]] : [[no, false, 'main'], [yes, true, 'risk']]);

export async function copy(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch { /* 舊的或 App 內建的瀏覽器：改用選取再複製 */ }
  const t = el('textarea', 'offpage');
  t.value = text;
  (document.querySelector('dialog[open]') || document.body).append(t);
  t.select();
  const ok = document.execCommand('copy');
  t.remove();
  return ok;
}

/** data 有給就是 POST，Blob 會原封不動送出去。出錯時丟 Problem，code 是後端給的代號。 */
export async function api(path, data, headers = {}) {
  const raw = data instanceof Blob;                  // 圖片：要上傳，後端還要做幾秒，所以等久一點
  let r, d = {};
  try {
    const signal = AbortSignal.timeout ? AbortSignal.timeout(raw ? 95_000 : data === undefined ? 20_000 : 40_000) : undefined;      // 開始直播要等 OBS，可能要二十幾秒
    r = await fetch(path, data === undefined ? { cache: 'no-store', redirect: 'manual', headers, signal } : {
      method: 'POST', redirect: 'manual', headers: { 'Content-Type': raw ? 'application/octet-stream' : 'application/json', ...headers }, body: raw ? data : JSON.stringify(data), signal });
    d = await r.json().catch(() => ({}));
  } catch {
    throw new Problem('offline');
  }
  if (r.type === 'opaqueredirect') throw new Problem('access');      // 中繼站不會轉址。會轉址的是管理頁前面的 Cloudflare Access：登入過期了
  if (!r.ok) throw new Problem(d.error || 'server', r.status, d);
  return d;
}

const drawn = new WeakMap();

/** 內容真的變了才重做，不然每秒更新會打斷正在按的人。 */
export function keep(box, key, make) {
  const k = JSON.stringify(key);
  if (drawn.get(box) === k) return;
  drawn.set(box, k);
  box.replaceChildren(...[make()].flat().filter(Boolean));
}

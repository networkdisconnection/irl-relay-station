// 文字和數字的寫法。T 是現在用的語言，只載入選到的那一份。
export let T = null;
let words = null;

/** 先把這種語言的文字載進來，還不換過去。 */
export const learn = async lang => (await (lang === 'cn' ? import('./cn.js') : import('./tw.js'))).default;

/** 換成這一份文字。 */
export function speak(book) {
  words = book;
  suit(phone());
  document.documentElement.lang = T.lang;
}

/** 這個人用哪一種手機：在懶人包選過就照選的，沒選過就看這個瀏覽器是不是在 Android 上。 */
export function phone() {
  try {
    const { ph } = JSON.parse(localStorage.getItem('pick') || '{}');
    if (ph === 'ios' || ph === 'and') return ph;
  } catch { /* 沒存過，或不給存 */ }
  return /android/i.test(navigator.userAgent) ? 'and' : 'ios';
}

/** 說明裡的 {app}、{go}、{end} 換成這種手機的說法：iPhone 是 Moblin 的按鈕名稱，Android 的 App 各家不同。 */
export function suit(ph) {
  T = words;
  T = worded(T, T.phone[ph]);
}

export const worded = (x, v) => (typeof x === 'string' ? fill(x, v) : Array.isArray(x) ? x.map(y => worded(y, v)) : Object.fromEntries(Object.entries(x).map(([k, y]) => [k, worded(y, v)])));

/** 這個瀏覽器上次選的語言。沒選過，或這個瀏覽器不給存，就是空的。 */
export function chosen(lang) {
  try {
    if (lang) localStorage.setItem('lang', lang);
    const v = localStorage.getItem('lang');
    return v === 'tw' || v === 'cn' ? v : '';
  } catch {
    return '';
  }
}

/** 告訴後端現在用的是哪一種。 */
export const lang = () => (T.lang === 'zh-Hans' ? 'cn' : 'tw');
export const guess = () => chosen() || (/^zh-(cn|sg|hans)/i.test(navigator.language) ? 'cn' : 'tw');

/** 裝置的名稱多半是懶人包幫忙取的，換語言時也要跟著換。使用者自己取的就照原樣。 */
const PRESET = [['我的手機', '我的手机'], ['家裡的電腦', '家里的电脑'], ['看畫面的電腦', '看画面的电脑'], ['手機定位', '手机定位'], ['電腦的 OBS', '电脑的 OBS'], ['Android', '安卓']];
export const called = label => (PRESET.find(both => both.includes(label)) || [label, label])[lang() === 'cn' ? 1 : 0];

export const fill = (text, v = {}) => tie(text.replace(/\{(\w+)\}/g, (all, k) => v[k] ?? all));

/** 空格的地方會換行。「90 天」、箭頭和它後面的字、「設定 OBS」這種名稱，要在同一行，所以換成不換行的空格。名稱在手機上不換：一行放不下，會變成「設／定 OBS」。 */
function tie(text) {
  const t = text.replace(/([\d}]) (?=[\u4e00-\u9fff])|→ /g, x => `${x.slice(0, -1)}\xa0`);
  return globalThis.innerWidth < 700 ? t : t.replace(/[「“][^「」“”]{1,14}[」”]/g, x => x.replaceAll(' ', '\xa0'));
}

export function dur(secs, t = T) {
  const s = Math.max(0, Math.round(secs)), h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60);
  if (h) return `${h} ${t.h}` + (m ? ` ${m} ${t.mins}` : '');
  if (m) return m < 10 && s % 60 ? `${m} ${t.m} ${s % 60} ${t.s}` : `${m} ${t.mins}`;
  return `${s} ${t.s}`;
}

export const mbps = kbps => (kbps / 1000).toFixed(1);
export const gb = bytes => (bytes / 1e9).toLocaleString('en-US', { maximumFractionDigits: bytes < 1e11 ? 1 : 0 });
export const clock = (at, secs) => new Date(at * 1000).toTimeString().slice(0, secs ? 8 : 5);
export const day = at => { const d = new Date(at * 1000); return `${d.getMonth() + 1}/${d.getDate()}`; };

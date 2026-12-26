// 功能、懶人包、設定都會用到的零件。
import { btn, busy, copy, el, svg, toast } from './dom.js';
import { qr } from './qr.js';
import { T } from './text.js';

/** 開關：標題、說明、右邊一個撥桿。change 失敗時撥回去。 */
export function toggle(title, note, on, change, off = false) {
  const box = el('input', 'sw');
  Object.assign(box, { type: 'checkbox', checked: on, disabled: off });
  box.setAttribute('role', 'switch');
  box.onchange = () => busy(box, async () => {
    try { await change(box.checked); } catch (e) { box.checked = !box.checked; throw e; }
  });
  return el('label', 'hd', el('strong', '', title), box, el('span', 'note', note));
}

/** 下拉選單。options：{值: 文字} 或 [[值, 文字]]。 */
export function choose(label, options, value, change, off = false) {
  const s = el('select');
  for (const [v, text] of Array.isArray(options) ? options : Object.entries(options)) {
    const o = el('option', '', text);
    o.value = v;
    s.append(o);
  }
  Object.assign(s, { value: String(value), disabled: off });
  let last = s.value;
  s.onchange = () => busy(s, async () => {
    try { await change(s.value); last = s.value; } catch (e) { s.value = last; throw e; }
  });
  return el('label', 'f', label, s);
}

/** 一排單選。 */
export function radios(label, options, value, change, off = false) {
  const name = `r${Math.random()}`;
  return el('fieldset', '', el('legend', '', label), el('div', 'pick', ...Object.entries(options).map(([v, text]) => {
    const i = el('input');
    Object.assign(i, { type: 'radio', name, value: v, checked: v === value, disabled: off });
    i.onchange = () => busy(i, async () => change(v));
    return el('label', '', i, el('span', '', text));
  })));
}

/** 可以複製的欄位：[標題, 內容, 說明]。 */
export function copyable(fields) {
  return el('ul', 'copyable', ...fields.map(([label, value, note]) => {
    const code = el('code', '', String(value));
    return el('li', '', el('strong', '', label), code, btn('small', T.copy, async () => {
      if (await copy(String(value))) return toast(T.copied);
      getSelection().selectAllChildren(code);          // 真的不能複製：至少先選好
    }), note ? el('span', 'note', note) : null);
  }));
}

export function picture(text) {
  const code = qr(text);
  if (!code) return el('p', 'note', T.tooLong);
  const g = svg('svg', { class: 'qr', viewBox: `-4 -4 ${code.size + 8} ${code.size + 8}`, role: 'img', 'aria-label': 'QR code', 'shape-rendering': 'crispEdges' });
  svg('path', { d: code.path, fill: '#000' }, g);
  return g;
}

/** 收起來的 QR code。打開時才畫，大的要算一下。 */
export function scan(title, text, open = false) {
  const d = el('details', '', el('summary', '', title));
  d.ontoggle = () => { if (d.open && d.children.length === 1) d.append(picture(text)); };
  d.open = open;
  return d;
}

/** 給另一個 App 開的連結。一定要是真的連結，用程式跳轉有些瀏覽器會擋。 */
export function open(text, href) {
  const a = el('a', 'btn main small', text);
  a.href = href;
  return a;
}

/** 別人的網站，開在新的分頁。 */
export function outside(text, href) {
  return Object.assign(el('a', 'btn small', text), { href, target: '_blank', rel: 'noreferrer' });
}

export function input(kind, value = '', most = 200) {
  const i = el(kind === 'long' ? 'textarea' : 'input');
  if (kind !== 'long') i.type = kind;
  return Object.assign(i, { value, maxLength: most, autocomplete: 'off', spellcheck: false });
}

/** 從頻道的網址或 @名稱，取出頻道名稱。 */
export const room = text => text.trim().replace(/^.*twitch\.tv\/|^@|[/?#].*$/gi, '');

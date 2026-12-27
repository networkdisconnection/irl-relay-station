// 只註冊、還不能直播的人看到的「直播」頁。畫面和按鈕就是真的那一頁（live.js），只是資料由這裡來演，不會送出任何東西。
import { el, svg } from './dom.js';
import { live } from './live.js';
import { radios } from './parts.js';
import { T } from './text.js';

const LINE = { kind: 'srt', nets: null, moves: 0, wait: 3000, size: [1920, 1080], tracks: ['H264', 'MPEG-4 Audio'], ok: true, wrong: null };
const DOES = { trial: 'trial', tried: 'ready', untrial: 'ready', start: 'ok', away: 'away', back: 'ok', stop: 'ready' };      // 按了哪個按鈕，會變成哪一種情況
const NOTES = { trial: ['trial'], ready: ['end', { by: 'me' }], ok: ['back', { by: 'me' }], away: ['away', { by: 'me' }], low: ['weak'], lost: ['lost'] };
const FAST = 6;                                      // 試播要看一分鐘的線路，這裡演快一點

/** 演出來的直播狀態。用起來跟 feed.js 的 Feed 一樣。 */
export class Demo {
  constructor(build) {
    const t = Math.floor(Date.now() / 1000);
    Object.assign(this, { build, room: true, points: [], events: [], state: null, kind: 'ok', from: t - 152, since: t - 2520, subs: new Set() });
    this.past = [[t - 2520, 'ok'], [t - 372, 'low'], [t - 318, 'ok'], [t - 186, 'lost'], [t - 152, 'ok']];      // 一打開就有一段過去，圖和紀錄才不會是空的
    for (let at = t - 600; at <= t; at += 5) this.points.push(this.point(at));
    const one = (kind, at, to, info = {}) => ({ kind, at, to, info, n: 1, secs: to - at });
    this.events = [one('lost', t - 186, t - 152), one('weak', t - 372, t - 318), one('start', t - 2520, t - 2520, { by: 'auto' }), one('on', t - 2523, t - 2523)];
    this.state = this.now0(t);
  }

  start() { this.timer = setInterval(() => this.tick(), 1000); }
  stop() { clearInterval(this.timer); }
  now() { return Date.now() / 1000; }
  stale() { return 0; }
  ask() {}

  get lines() { return T.demoChat.map(([who, text]) => ({ who, text })); }

  listen(fn) {
    this.subs.add(fn);
    return () => this.subs.delete(fn);
  }

  tell(m) { for (const fn of this.subs) fn(m); }
  put() { this.tell({ t: 'hello' }); }

  /** 那個時間是哪一種情況。 */
  was(at) { return this.past.findLast(([from]) => from <= at)?.[1] || 'ready'; }

  /** 那個時間的上傳速度。用幾個波疊起來，看起來就有自然的起伏，而且每次打開都一樣。 */
  speed(at) {
    const wave = Math.sin(at / 9) + Math.sin(at / 23 + 1) + .6 * Math.sin(at / 4.1);
    return Math.round({ low: 560 + 90 * wave, lost: 0, ready: 0 }[this.was(at)] ?? 5150 + 170 * wave);
  }

  point(at) {
    const kbps = this.speed(at), kind = this.was(at);
    return { t: 'point', at, kbps, low: Math.round(kbps * .93), mark: kind === 'low' ? 'low' : ['lost', 'away'].includes(kind) ? 'card' : '' };
  }

  now0(t) {
    const { kind } = this, secs = t - this.from, on = !['ready', 'trial'].includes(kind), weak = kind === 'low', here = !['ready', 'lost'].includes(kind) && (kind !== 'trial' || secs > 1);
    const live = on ? (t - this.since) * 1.3e6 : null;
    return {
      t: 'state', at: t, mode: 'relay', air: kind === 'trial' ? 'trial' : on ? 'on' : 'off', state: on ? kind : kind === 'trial' ? 'trial' : 'ready', since: on ? this.since : null, auto: true, tried: true, hold: false,
      gone: kind === 'lost' ? secs : null, left: kind === 'lost' ? Math.max(0, 600 - secs) : null, refused: null, prog: null, obs: null, drops: 0, block: null, solo: null, pc: true, agent: null, backup: false,
      phone: here ? { ...LINE, kbps: this.speed(t), rtt: weak ? 310 : 46, loss: weak ? 9.4 : .2, lost: weak ? 214 : 3 } : null,
      out: on || (kind === 'trial' && secs > 3) ? 'forwarding' : 'idle', line: kind === 'trial' && here ? { secs: Math.min(60, (secs - 1) * FAST), good: true, slow: false, kbps: 5100 } : null,
      used: { live, month: 38.4e9 + (live || 0), quota: 300e9 } };
  }

  tick() {
    const t = Math.floor(this.now());
    this.state = this.now0(t);
    if (t % 5 === 0) this.points = [...this.points.filter(p => p.at > t - 600), ...(this.kind === 'ready' ? [] : [this.point(t)])];
    this.tell(t % 5 ? { t: 'state' } : { t: 'point' });
  }

  /** 換成另一種情況。 */
  turn(kind) {
    const t = Math.floor(this.now()), was = this.kind;
    if (kind === was) return;
    const idle = ['ready', 'trial'].includes(was), [note, info = {}] = idle && kind !== 'ready' && kind !== 'trial' ? ['start', { by: 'me' }] : was === 'trial' ? ['tried'] : NOTES[kind];
    if (idle) this.since = t;
    if (!(kind === 'ok' && ['low', 'lost'].includes(was))) this.events = [{ kind: note, at: t, to: t, info, n: 1, secs: 0 }, ...this.events];      // 訊號自己恢復的，不用另外寫
    Object.assign(this, { kind, from: t, past: [...this.past, [t, kind]] });
    this.state = this.now0(t);
    this.put();
  }

  /** 按了直播頁的按鈕。 */
  act(what) { this.turn(DOES[what]); }
}

/** 觀眾看到的畫面：一條路、山和太陽，或是「馬上回來」。 */
function scenery() {
  const g = svg('svg', { viewBox: '0 0 160 90', preserveAspectRatio: 'xMidYMid slice', 'aria-hidden': 'true' });
  for (const [d, fill] of [['M0 0H160V90H0z', '#8fc3e0'], ['M0 58L34 30L58 50L92 22L126 48L160 34V90H0z', '#5d8b7c'], ['M0 62H160V90H0z', '#7ba05b'], ['M74 62H86L124 90H36z', '#4d555a']]) svg('path', { d, fill }, g);
  svg('circle', { cx: 128, cy: 17, r: 8, fill: '#ffe08a' }, g);
  svg('path', { d: 'M80 64V69M80 73V79M80 83V90', stroke: '#f2f4f4', 'stroke-width': 1.6 }, g);
  return g;
}

export function demo(root, ctx) {
  const { feed } = ctx, off = live(root, ctx), pick = radios('', T.demoPick, feed.kind, k => feed.turn(k), 'tiles'), text = el('b'), tv = el('div', 'tv', scenery(), text);
  tv.setAttribute('role', 'img');
  pick.setAttribute('aria-label', T.demo);
  root.classList.add('demo');
  root.prepend(el('section', 's-demo', el('div', '', el('h2', '', T.demo), el('p', 'note', T.demoNote), pick), el('div', 'seen', el('p', 'note', T.sees2), tv)));
  const show = () => {
    const { kind } = feed;
    for (const i of pick.querySelectorAll('input')) i.checked = i.value === kind;      // 按了下面的按鈕，這裡也要跟著變
    tv.dataset.kind = kind;
    text.textContent = T.view[kind];
    tv.setAttribute('aria-label', `${T.sees2}：${T.view[kind]}`);
  };
  const quiet = feed.listen(show);
  show();
  return () => { quiet(); off(); };
}

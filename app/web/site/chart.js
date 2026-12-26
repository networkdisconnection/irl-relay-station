// 手機上傳速度的圖：最近 10 分鐘，5 秒一點。沒有資料的地方斷開，不連成一條假的線。
import { el, svg } from './dom.js';
import { clock, T } from './text.js';

const SPAN = 600, GAP = 12, L = 22, R = 6, TOP = 10, BOTTOM = 24;

export class Chart {
  constructor(box) {
    this.box = box;
    this.at = null;                                  // 手指停在哪個時間
    box.setAttribute('role', 'img');
    box.onpointermove = e => this.point(this.t - SPAN + (e.clientX - box.getBoundingClientRect().left - L) / (this.w - L - R) * SPAN);
    box.onpointerleave = box.onblur = () => this.point(null);
    box.onfocus = () => { if (box.matches(':focus-visible')) this.point(this.t); };
    box.onkeydown = e => {
      const step = { ArrowLeft: -5, ArrowRight: 5 }[e.key];
      if (!step) return;
      e.preventDefault();
      this.point((this.at ?? this.t) + step);
    };
  }

  /** points：[{at, kbps, low, mark}]，t 是後端現在的時間。 */
  draw(points, t) {
    const { box } = this;
    this.t = t;
    this.points = points = points.filter(p => p.at > t - SPAN);
    box.replaceChildren();
    if (!points.length) {
      box.removeAttribute('tabindex');
      box.append(el('p', 'note', T.chartEmpty));
      return;
    }
    box.tabIndex = 0;
    box.setAttribute('aria-label', T.chart);
    const w = this.w = box.clientWidth, h = innerWidth >= 960 ? 240 : 190, most = Math.max(6.6, ...points.map(p => p.kbps / 1000 * 1.05));
    const x = this.x = at => L + (w - L - R) * (at - t + SPAN) / SPAN, y = this.y = v => TOP + (h - TOP - BOTTOM) * (1 - v / most);
    const g = svg('svg', { width: w, height: h, viewBox: `0 0 ${w} ${h}`, 'aria-hidden': 'true' }, box);
    let from = null;
    points.forEach((p, i) => {                       // 訊號弱、離線卡的時段塗底色
      if (from === null && p.mark) from = i;
      const next = points[i + 1];
      if (from !== null && (!next || next.mark !== points[from].mark || next.at - p.at > GAP)) {
        const a = Math.max(L, x(points[from].at - 5));
        svg('rect', { x: a, y: TOP, width: Math.max(4, x(p.at) - a), height: h - TOP - BOTTOM, fill: `var(--band-${points[from].mark === 'card' ? 'stop' : 'care'})` }, g);
        from = null;
      }
    });
    const step = most > 14 ? 5 : 2;
    for (let v = 0; v <= most; v += step) {
      svg('line', { x1: L, x2: w - R, y1: y(v), y2: y(v), stroke: 'var(--rule)', 'stroke-width': 1 }, g);
      svg('text', { x: L - 7, y: y(v) + 4, 'text-anchor': 'end' }, g, v);
    }
    for (const i of w < 300 ? [0, 2, 5] : [0, 1, 2, 3, 4, 5]) {
      svg('text', { x: x(t - SPAN + i * 120), y: h - 5, 'text-anchor': i === 0 ? 'start' : i === 5 ? 'end' : 'middle' }, g, i === 5 ? T.cur : clock(t - SPAN + i * 120));
    }
    svg('line', { x1: L, x2: w - R, y1: y(.8), y2: y(.8), stroke: 'var(--ink2)', 'stroke-width': 1.5, 'stroke-dasharray': '5 4' }, g);
    let d = '', last = -1e9;
    for (const p of points) {
      d += (p.at - last > GAP ? 'M' : 'L') + x(p.at).toFixed(1) + ' ' + y(p.kbps / 1000).toFixed(1);
      last = p.at;
    }
    svg('path', { d, fill: 'none', stroke: 'var(--ink)', 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }, g);
    this.hair = svg('line', { y1: TOP, y2: h - BOTTOM, stroke: 'var(--ink)', 'stroke-width': 1 }, g);
    this.dot = svg('circle', { r: 5, fill: 'var(--ink)', stroke: 'var(--page)', 'stroke-width': 2 }, g);
    this.tip = el('div', 'tip');
    box.append(this.tip);
    this.point(this.at);
  }

  /** 顯示離這個時間最近的那一點。 */
  point(at) {
    if (!this.points || !this.points.length) return;
    const shown = at !== null, p = shown && this.points.reduce((a, b) => (Math.abs(b.at - at) < Math.abs(a.at - at) ? b : a));
    this.at = shown ? p.at : null;
    this.hair.style.display = this.dot.style.display = shown ? '' : 'none';
    this.tip.hidden = !shown;
    if (!shown) return;
    const x = this.x(p.at);
    this.hair.setAttribute('x1', x);
    this.hair.setAttribute('x2', x);
    this.dot.setAttribute('cx', x);
    this.dot.setAttribute('cy', this.y(p.kbps / 1000));
    this.tip.replaceChildren(el('b', 'n', `${(p.kbps / 1000).toFixed(1)} Mbps`), el('span', 'n', clock(p.at, true)));
    this.tip.style.left = Math.max(0, Math.min(this.w - this.tip.offsetWidth, x > this.w / 2 ? x - this.tip.offsetWidth - 10 : x + 10)) + 'px';
  }

  /** 每分鐘一列：[時間, 平均, 最低]，給不看圖的人。 */
  rows() {
    const by = new Map();
    for (const p of this.points || []) {
      const m = Math.floor(p.at / 60) * 60;
      by.set(m, [...(by.get(m) || []), p]);
    }
    return [...by].map(([m, ps]) => [clock(m), (ps.reduce((n, p) => n + p.kbps, 0) / ps.length / 1000).toFixed(1), (Math.min(...ps.map(p => p.low)) / 1000).toFixed(1)]);
  }
}

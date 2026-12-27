// 直播頁：看板、按鈕、試播的檢查、上傳速度、聊天室、時間軸、詳細數據。
import { ask, btn, el, keep, toast } from './dom.js';
import { Chart } from './chart.js';
import { behind, checks, happened, look } from './model.js';
import { stops } from './route.js';
import { call, load } from './session.js';
import { clock, fill, gb, mbps, T } from './text.js';
import { cheer } from './words.js';

const SENDS = { scene: 'back', stopnow: 'stop', untrial: 'stop', again: 'start' };      // 名稱不同、後端是同一個動作
const ASKS = {
  stop: () => ask(T.askStop, T.act.stop, T.askStop[2], ''),
  solo: ({ state: s }) => {
    const [title, text] = s && s.mode === 'via' ? T.askVia : s && s.agent && s.agent.full ? T.askSwap : T.askSolo;
    return ask([title, text + (s && s.phone && s.phone.tracks.includes('H265') ? T.askHevc : '')], T.act.solo, T.cancel);
  } };
const GOES = { setph: 'phone', setobs: 'pc', setkey: 'key', mend: 'agent' };            // 到懶人包的哪一步

/** 換直播方式：relay 只用手機，obs 搭配電腦，via 搭配打不開 Twitch 的電腦。 */
export async function through(mode, feed) {
  await call('/api/me/settings', { mode });
  await load();
  feed.ask();
}

/** 直播的動作。懶人包的試播也用這一個。 */
export async function act(what, { feed, go }) {
  if (GOES[what]) return go('help', GOES[what]);
  if (ASKS[what] && !await ASKS[what](feed)) return;
  if (what === 'relay') await through('relay', feed);
  else {
    const s = feed.state;
    if (s && (what === 'again' || what === 'pc' || (what === 'start' && s.mode === 'via' && !s.prog))) toast(T.calling);      // 要等 OBS 把畫面送過來
    const does = SENDS[what] || what;
    feed.put(feed.act ? feed.act(does) : await call('/api/me/live', { do: does }));      // 示範用的（demo.js）自己會演
  }
  toast(T.did[what]);
}

/** 試播時一項一項打勾的清單。 */
export function checklist(state) {
  return checks(state, T).map(({ mark, title, sub }) => {
    const mk = el('span', 'mk');
    mk.dataset.s = mark;
    return el('li', '', mk, el('div', '', el('strong', '', title), el('br'), el('span', 'note', sub)));
  });
}

function numbers(s) {
  const D = T.d, p = s.phone, out = [], head = x => out.push([x]), row = (a, b) => out.push([a, b]);
  const know = (v, text) => (v == null ? D.none : text);
  const held = x => x.wait && row(D.wait, `${x.wait / 1000} ${T.s}`);      // 手機的 App 或 OBS 設定的 latency
  const moved = x => x.moves && row(D.moves, fill(D.moved, { n: x.moves }));
  const came = (title, x) => {
    head(title);
    held(x);
    row(D.rtt, know(x.rtt, fill(D.ms, { n: x.rtt })));
    row(D.loss, know(x.loss, `${x.loss}%`));
    row(D.lost, know(x.lost, fill(D.packets, { n: x.lost })));
    row(D.line, x.nets ? fill(D.bonded, { n: x.nets.length }) : x.kind.toUpperCase());
    if (x.nets) row(D.each, `${x.nets.map(mbps).join(T.and)} Mbps`);
    moved(x);
    if (x.size) row(D.video, `${x.size.join('×')}　${x.tracks.filter(t => t !== 'MPEG-4 Audio').join().replace('H26', 'H.26')}`);
  };
  const late = behind(s);
  if (late) {
    head(D.late);
    for (const [k, n] of late.parts) row(D[k], fill(k === 'seen' ? D.about : D.secs, { n }));
    row(D.sum, fill(D.about, { n: late.secs }));
  }
  if (p) came(D.phone, p);
  if (s.obs) {
    head(D.obs);
    held(s.obs);
    row(D.rtt, know(s.obs.rtt, fill(D.ms, { n: s.obs.rtt })));
    row(D.resent, know(s.obs.resent, `${s.obs.resent}%`));
    moved(s.obs);
  }
  if (s.prog) {
    came(D.prog, s.prog);
    row(D.speed, `${mbps(s.prog.kbps)} Mbps`);
  }
  if (s.mode !== 'obs' && s.air !== 'off') {
    head(D.out);
    row(D.up, D.state[s.out] || D.state.idle);
    row(D.sound, D.sound48);
  }
  head(D.use);
  if (s.used.live != null) row(D.live, fill(D.gb, { n: gb(s.used.live) }));
  row(D.month, fill(D.of, { n: gb(s.used.month), max: gb(s.used.quota) }));
  return out;
}

export function live(root, ctx) {
  const { feed } = ctx;
  const title = el('h2'), sub = el('p'), route = el('ol', 'route'), sign = el('div', 'sign', title, sub, route), acts = el('div', 'acts');
  title.setAttribute('aria-live', 'polite');

  const list = el('ul', 'checks'), test = el('section', 's-test', list);
  const now = el('span', 'now n'), plot = el('div', 'plot'), key = el('div', 'key'), rows = el('tbody', 'n');
  const table = el('details', '', el('summary', '', T.table), el('table', '', el('thead', '', el('tr', '', el('th', '', T.tTime), el('th', 'r', T.tAvg), el('th', 'r', T.tLow))), rows));
  const graph = el('section', 's-chart', el('div', 'row', el('h2', '', T.chart), now), plot, key, table);
  const chat = el('ul', 'chat'), chatNote = el('p', 'note'), talk = el('section', 's-chat', el('h2', '', T.chat), chat, chatNote);
  const log = el('ol', 'log'), data = el('dl', 'data');
  const fix = btn('small', T.fixDo, () => act('rewire', ctx)), fixes = el('div', 'fix', el('p', '', el('strong', '', T.fix), el('br'), el('span', 'note', T.fixNote)), fix);
  const more = el('section', 's-more', el('details', '', el('summary', '', T.more), data), fixes);
  root.className = 'live';
  root.append(sign, acts, test, graph, el('div', 'side', talk, el('section', 's-log', el('h2', '', T.log), log), more));
  chat.tabIndex = 0;

  const chart = new Chart(plot);
  let drawn = 0;

  function board(s, stale) {
    const m = look(s, T, stale);
    sign.dataset.tone = m.tone;
    keep(title, m.title, () => document.createTextNode(m.title));
    sub.textContent = m.sub;
    route.dataset.n = m.stops.length;
    root.dataset.acts = m.acts.length;
    keep(route, [m.stops, m.legs], () => stops(m.stops, m.legs));
    keep(acts, m.acts, () => m.acts.map(a => {
      const b = btn(a.main ? 'main' : a.act === 'stop' ? 'risk' : '', T.act[a.act], () => act(a.act, ctx));
      b.disabled = a.off;
      return b;
    }));
  }

  function lines(m) {
    const bottom = chat.scrollHeight - chat.scrollTop - chat.clientHeight < 40, lang = T.lang === 'zh-Hans' ? 'cn' : 'tw';
    const line = x => (x.kind ? el('li', 'up', el('b', '', cheer(x, lang)), el('span', '', x.text)) : el('li', '', el('b', '', x.who), el('span', '', x.text)));
    if (m && m.t === 'chat') chat.append(...m.lines.map(line));
    else chat.replaceChildren(...feed.lines.map(line));
    while (chat.children.length > 100) chat.firstChild.remove();
    if (bottom) chat.scrollTop = chat.scrollHeight;
    chatNote.textContent = !feed.room ? T.chatNone : !feed.lines.length ? T.chatQuiet : feed.act ? '' : T.chatNote;
  }

  function draw(m) {
    const s = feed.state, t = feed.now();
    board(s, feed.stale());
    if (!s) return;
    test.hidden = s.air !== 'trial';
    if (!test.hidden) keep(list, checks(s, T), () => checklist(s));
    now.textContent = s.phone ? `${mbps(s.phone.kbps)} Mbps` : '';
    if (!m || m.t === 'hello' || m.t === 'chat') { if (m || !chat.childElementCount) lines(m); }
    if (!m || m.t === 'hello') {
      keep(log, [feed.events, Math.floor(t / 10)], () => (feed.events.length ? feed.events.slice(0, 12).map(e => {
        const { what, ago } = happened(e, T, t), when = e.at === e.to || clock(e.at) === clock(e.to) ? clock(e.to) : `${clock(e.at)}–${clock(e.to)}`;
        return el('li', '', el('time', 'n', ago || when), el('span', '', what));
      }) : el('li', '', el('span', 'note', T.logEmpty))));
    }
    if (!m || m.t !== 'chat') keep(data, numbers(s), () => numbers(s).flatMap(([a, b]) => (b === undefined ? [el('dt', 'g', a)] : [el('dt', '', a), el('dd', 'n', b)])));
    fixes.hidden = s.mode === 'relay';
    fix.disabled = !s.obs;
    if (Date.now() - drawn > 5000 || (m && ['hello', 'point'].includes(m.t))) paint(s, t);
  }

  function paint(s, t) {
    drawn = Date.now();
    chart.draw(feed.points, t);
    const K = s.mode === 'relay' ? T.keyRelay : T.keyObs, some = Boolean(feed.points.length);
    key.hidden = table.hidden = !some;
    keep(key, K, () => K.map((x, i) => el('span', '', el('i', ['t', '', 's'][i]), x)));
    keep(rows, chart.rows(), () => chart.rows().map(r => el('tr', '', ...r.map((x, i) => el('td', i ? 'r' : '', x)))));
  }

  const resized = new ResizeObserver(() => { if (feed.state) paint(feed.state, feed.now()); });
  resized.observe(plot);
  const off = feed.listen(draw);
  draw(null);
  return () => { off(); resized.disconnect(); };
}

// 功能頁：每一項開關、即時預覽、Twitch 帳號、手機定位、把浮層放進畫面。
import { ask, btn, complain, copy, el, glide, keep, svg, toast } from './dom.js';
import { arrange, pieces } from './fit.js';
import { choose, copyable, input, open, outside, radios, scan, toggle } from './parts.js';
import { call, load, me } from './session.js';
import { dur, fill, phone, T } from './text.js';
import { words } from './words.js';

const MOST = { text: 40, open: 20, away: 20, end: 20 };                  // 自己填的字最多幾個，跟後端一樣
/** 還沒有資料時，預覽先放的範例。 */
const SAMPLE = {
  weather: (opt, city) => ({ temp: 24, code: 2, day: true, city }), clock: () => ({}),
  alert: () => ({ kind: 'sub', who: T.someone, n: 3 }), status: opt => ({ kbps: 5200, rtt: opt.show === 'both' ? 48 : null }), speed: () => ({ kmh: 4.8, km: 6.2 }) };

function tinyMap() {
  const g = svg('svg', { viewBox: '0 0 110 75' });
  for (const d of ['M0 18H110', 'M0 52H110', 'M26 0V75', 'M74 0V75']) svg('path', { d, stroke: '#fff', 'stroke-width': 6, fill: 'none' }, g);
  svg('path', { d: 'M8 70L26 52H74V18H96', stroke: '#0a4da2', 'stroke-width': 4, fill: 'none', 'stroke-linejoin': 'round' }, g);
  svg('circle', { cx: 96, cy: 18, r: 6, fill: '#0a4da2', stroke: '#fff', 'stroke-width': 2.5 }, g);
  return el('b', 'map', g);
}

/** first：換頁之前就先要的資料（app.js）。多半已經拿到了，所以一打開就是完整的。 */
export function features(root, { feed, go }, first) {
  const lang = T.lang === 'zh-Hans' ? 'cn' : 'tw', opened = new Set();
  const prev = el('div', 'prev'), list = el('ul', 'feat'), where = el('div'), home = el('div'), put = el('div'), twitch = el('div');
  const spot = el('section', '', el('h2', '', T.loc), where, el('p', 'note', T.locNote), home), trial = me.guest;      // 試用：只在這一頁裡變，什麼都不存
  let d = null, given = null, corners = {};
  prev.setAttribute('role', 'img');
  prev.setAttribute('aria-label', T.preview);
  root.className = 'feats';
  new ResizeObserver(() => arrange(prev, corners)).observe(prev);                      // 換到這一頁才看得到，那時候才量得出來
  const source = (name, href) => Object.assign(el('a', '', name), { href, target: '_blank', rel: 'noreferrer' });          // 資料的授權要求寫出來源
  const credit = el('p', 'note', T.credit[0], source('Open-Meteo（CC BY 4.0）', 'https://open-meteo.com/'), T.credit[1], source('OpenStreetMap（ODbL）', 'https://www.openstreetmap.org/copyright'), T.credit[2]);
  root.append(el('div', 'lead', el('h2', '', T.feat), el('p', '', trial ? T.featTry : T.featNote)), el('div', 'pair', el('div', 'look', prev), el('section', 'flist', list, credit)),
    el('div', 'side', ...(trial ? [el('section', '', el('h2', '', T.later[0]), el('ul', 'do', ...T.later[1].map(x => el('li', '', x))))]
      : [spot, el('section', '', el('h2', '', T.put), el('p', 'note', T.putNote), put)])));

  async function refresh(got) {
    if (trial) {
      d ||= await got;
      d.loc.linked = true;                           // 速度和地圖也用範例顯示
      return preview();
    }
    const asking = d && d.follow && d.follow.state === 'asking';
    d = await (got || call('/api/me/features'));
    if (asking && d.follow.state === 'on') {         // 剛連接好。頻道名稱沒填過的話，後端會順便填
      await load();
      toast(T.followDid);
    }
    preview();
    place();
    alerts();
  }

  function preview() {
    const have = Object.fromEntries(d.items.map(i => [i.name, i]));
    let sampled = false;
    corners = {};
    for (const [name, f] of Object.entries(d.features)) {
      if (!f.on || name === 'screen') continue;
      const item = have[name], needs = ['speed', 'map'].includes(name) && !d.loc.linked;
      if (needs || (name === 'text' && !item)) continue;
      const [, tw, cn] = d.cities.find(([id]) => id === f.opt.city) || d.cities[0], shown = item || (SAMPLE[name] && { name, opt: f.opt, data: SAMPLE[name](f.opt, lang === 'cn' ? cn : tw) });
      const text = name === 'map' ? '' : name === 'cap' ? T.capHere : words(shown, lang, feed.now() * 1000);
      const chip = name === 'map' ? tinyMap() : ['alert', 'text', 'cap'].includes(name) ? el('b', name, text) : el('b', '', ...pieces(text));
      if (f.opt.size) chip.dataset.size = f.opt.size;
      sampled ||= !item && name in SAMPLE;
      (corners[f.at] ||= el('div', f.at)).append(chip);
    }
    prev.replaceChildren(el('span', '', el('span', '', T.preview, sampled && el('br'), sampled && T.sample)), ...Object.values(corners));
    arrange(prev, corners);
  }

  async function change(name, what) {
    if (trial) {
      const f = d.features[name];
      Object.assign(f, what, { opt: { ...f.opt, ...what.opt } });
      return preview();
    }
    d.features[name] = await call('/api/me/feature', { name, ...what });
    toast(T.saved);
    await refresh();
  }

  function options(name) {
    const f = d.features[name], set = opt => change(name, { opt }), out = [];
    for (const [k, [label, values]] of Object.entries(T.mod[name][2])) {
      if (MOST[k]) {
        const i = input('text', f.opt[k], MOST[k]), none = el('p', 'note', T.textNone), told = () => { none.hidden = k !== 'text' || Boolean(i.value.trim()); };      // 其他的沒填，會用預設的字
        i.onchange = () => set({ [k]: i.value.trim() }).then(told, e => { i.value = f.opt[k]; complain(e); });
        told();
        out.push(el('label', 'f', label, i), none);
      } else if (k === 'city') {
        if (f.opt.by === 'pick') out.push(choose(label, d.cities.map(([id, tw, cn]) => [id, lang === 'cn' ? cn : tw]), f.opt.city, v => set({ city: v })));
      } else {
        const number = typeof f.opt[k] === 'number';   // 物件的鍵一律是字串，送回去要換回數字
        out.push(choose(label, number ? Object.keys(values).sort((a, b) => (a === '0') - (b === '0') || a - b).map(v => [v, values[v]]) : values, f.opt[k],
          async v => { await set({ [k]: number ? Number(v) : v }); if (k === 'by') draw(name); }));
      }
    }
    if (name === 'screen') {                         // 有人把這裡當成聊天室的指令來填
      if (['open', 'away', 'end'].some(k => /^[!！]/.test(f.opt[k]))) out.push(el('p', 'note', T.screenOrders));
    } else {
      const spots = Object.entries(T.at5).filter(([at]) => name === 'cap' || at !== 'bc');
      out.push(choose(T.at, spots, f.at, at => change(name, { at })));
    }
    out.forEach(e => e.classList.toggle('long', Boolean(e.querySelector('input')) || [...e.querySelectorAll('option')].some(o => o.text.length > 9)));      // 要打字的，和一欄放不下的，自己用一整列
    return el('div', 'opt', ...out);
  }

  /** 通知要用的兩樣：Twitch 帳號（追隨），和聊天室的頻道名稱（其他幾種）。 */
  function alerts() {
    const f = d.follow, room = me.settings.twitch, need = (text, ...more) => el('div', 'need', text && el('span', '', text), ...more);
    const go2 = async what => { d.follow = await call('/api/me/follow', { do: what }); alerts(); };
    const link = {
      off: () => need(T.follow.off, btn('small', T.followDo, () => go2('start'))),
      again: () => need(fill(T.follow.again, f), btn('small', T.followAgain, () => go2('start'))),
      asking: () => [need(T.follow.asking), el('p', 'code n', f.code), need('', outside(T.followOpen, f.url), btn('small', T.followCopy, async () => { if (await copy(f.url)) toast(T.copied); }), btn('small', T.cancel, () => go2('stop'))),
        el('p', 'note', T.follow.far), scan(T.followQr, f.url)],
      on: () => [need(fill(T.follow.on, f), btn('small soft', T.followStop, async () => {
        if (!await ask(T.askFollow, T.followStop, T.cancel, '')) return;
        await go2('stop');
        toast(T.followGone);
      })), room && room.toLowerCase() !== f.login.toLowerCase() && el('p', 'note', fill(T.follow.other, { room }))] };
    keep(twitch, [f, room], () => [f && link[f.state](), room ? need('', btn('small', T.alertTry, async () => { await call('/api/me/alert', {}); toast(T.alertSent); await refresh(); }))
      : need(T.needRoom, btn('small', T.toSet, () => go('set')))].flat());
  }

  /** 一項功能。開關或選項變了，只重做這一項。 */
  function draw(name) {
    const [title, note] = name === 'alert' && !d.follow ? T.alert0 : T.mod[name], f = d.features[name];
    const li = el('li', '', toggle(title, note, f.on, async on => { await change(name, { on }); draw(name); }));
    li.dataset.name = name;
    if (f.on) {
      if (!d.loc.linked && (['speed', 'map'].includes(name) || f.opt.by === 'phone')) {
        li.append(el('div', 'need', el('span', '', T.needLoc), btn('small', T.locDo, () => { glide(spot); return connect(); })));
      }
      if (name === 'alert' && !trial) li.append(twitch);
      if (name === 'cap') li.append(el('p', 'note', T.capNote));
      if (name === 'map') li.append(el('p', 'note', T.noMap));
      const more = el('details', '', el('summary', '', T.opts), options(name));
      if (name === 'text' && !f.opt.text) opened.add(name);      // 還沒填的話，打開了也看不到東西，所以直接請人填
      more.open = opened.has(name);
      more.ontoggle = () => (more.open ? opened.add(name) : opened.delete(name));
      li.append(more);
    }
    const old = list.querySelector(`[data-name="${name}"]`);
    if (old) old.replaceWith(li);
    else list.append(li);
  }

  /** 要列出來的項目。只用手機直播時，用不到 OBS 的開場、暫離、收播。 */
  const names = () => Object.keys(T.mod).filter(name => name !== 'screen' || me.mode !== 'relay');

  /** 手機定位的狀態和按鈕。 */
  function place() {
    const { linked, share, secs, china } = d.loc, key = JSON.stringify([linked, share, secs === null, china, Boolean(given)]);
    const text = china ? T.locChina : !linked ? T.locOff : !share ? T.locStop : secs === null ? T.locWait : fill(T.locOn, { t: secs < 10 ? T.now : fill(T.ago, { t: dur(secs) }) });
    if (where.dataset.k !== key) {
      where.dataset.k = key;
      where.replaceChildren(el('p'));
      if (given) {
        where.append(el('ol', 'do', ...T.locSteps.map(x => el('li', '', x))), open(T.locOpen, given.link), scan(T.locQr, given.link));
      } else if (!me.settings.china) {
        if (!linked) where.append(btn('small main', T.locDo, connect));
        else {
          where.append(btn('small', share ? T.locPause : T.locResume, async () => {
            await call('/api/me/share', { on: !share });
            toast(T.saved);
            await refresh();
          }), btn('small', T.locAgain, connect));
        }
      }
      home.replaceChildren(...(linked && share && secs !== null ? [el('h2', '', T.home), el('p', 'note', T.homeNote), btn('small', T.homeDo, async () => {
        if (!await ask(T.askHome, T.homeDo, T.cancel)) return;
        await call('/api/me/home', {});
        toast(T.homeDid);
      })] : []));
    }
    where.firstChild.textContent = text;
  }

  async function connect() {
    given = await call('/api/me/loc', { label: T.loc });
    await refresh();
    names().forEach(draw);
  }

  let to = me.mode === 'relay' ? phone() : 'obs', url = '';
  function putting() {
    put.replaceChildren(radios('', Object.fromEntries(Object.entries(T.putWhere).map(([k, [name]]) => [k, name])), to, v => { to = v; putting(); }),
      el('p', '', T.putWhere[to][1]),
      ...(url ? [copyable([[T.field.overlay, url]]), el('p', 'note', T.putOnce)] : [btn('small', T.putDo, async () => {
        url = (await call('/api/me/overlay', { label: T.putWhere[to][0] })).url;
        putting();
      })]),
      ...(to === 'obs' ? [el('p', 'note gap', T.putPhone), btn('small', T.act.setobs, () => go('help', me.mode === 'relay' ? 'watch' : 'pc'))] : []));
  }

  if (!trial) putting();
  const timer = setInterval(() => { if (!document.hidden && d) refresh().catch(() => {}); }, 5000);
  (async () => {
    await refresh(first);
    names().forEach(draw);
  })().catch(() => list.replaceChildren(el('li', '', btn('small', T.retry, () => location.reload()))));
  return () => clearInterval(timer);
}

// 懶人包：選好怎麼播，只列出要做的步驟。會產生碼的步驟，做完當場就能試播。
// 要不要用電腦，選的是 no、out、cn，對應的直播方式是 relay、obs、via。
import { APPS, importing, paced, quality, WAITS } from './apps.js';
import { btn, copy, el, keep, toast } from './dom.js';
import { reach } from './enter.js';
import { act, checklist, through } from './live.js';
import { checks, passable } from './model.js';
import { choose, commands, copyable, input, open, outside, radios, scan } from './parts.js';
import { stops } from './route.js';
import { call, load, me } from './session.js';
import { target } from './settings.js';
import { fill, lang, phone as handset, suit, T, worded } from './text.js';

const MODES = { no: 'relay', out: 'obs', cn: 'via' }, LOOK = { pc: 'cards', app: 'cards' };      // 沒寫的都是一條分成幾格
const USES = ['live', 'low', 'brb', 'away', 'open', 'end'];          // 場景的用途，見 relay/obs.py 的 ROLES
const mine = () => Object.keys(MODES).find(k => MODES[k] === me.mode);

/** 上次選的走法，只記在這個瀏覽器。 */
function remembered() {
  const pick = { pc: mine(), ph: handset(), cam: 'none', app: 'iw', net: 'one', lat: '3', fps: '30', fmt: 'avc' };
  try {
    const saved = JSON.parse(localStorage.getItem('pick') || '{}');
    for (const k in pick) if (Object.hasOwn(T.pick[k][1], saved[k])) pick[k] = saved[k];
    pick.own = saved.own === true;                                         // Moblin 裡已經有自己的設定，要保留
  } catch { /* 沒存過，或不給存 */ }
  return pick;
}

/** 場景檔裡的名稱是繁體，用簡體的人換成簡體。場景的名稱，中繼站兩種都認得（relay/obs.py 的 ROLES）。 */
const CN = {
  'IRL 中繼站': 'IRL 中转站', 開場: '开场', 實況: '直播', 低碼率: '低码率', 馬上回來: '马上回来', 暫離: '暂离', 手機的畫面: '手机的画面', 控制頁: '控制页', 畫面資訊: '画面信息',
  開場的畫面: '开场的画面', 馬上回來的畫面: '马上回来的画面', 暫離的畫面: '暂离的画面', 收播的畫面: '收播的画面' };

/** 場景檔範本裡的空格，換成這個人的值。範本的約定寫在 docs/obs-template.md。 */
export function filled(template, given, cn = false) {
  const values = { SITE: location.origin, PULL: given.pull, AGENT: given.agent.split('#')[1], OVERLAY: given.overlay.split('#')[1] };
  return template.replaceAll('"{{LEVEL}}"', String(given.level)).replace(/"((?:[^"\\]|\\.)*)"/g, (all, x) => (cn && Object.hasOwn(CN, x) ? `"${CN[x]}"` : all))
    .replace(/\{\{(\w+)\}\}/g, (all, k) => (k in values ? JSON.stringify(values[k]).slice(1, -1) : all));
}

function save(name, text) {
  const a = el('a');
  a.href = URL.createObjectURL(new Blob([text], { type: 'application/json' }));
  a.download = name;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 60_000);
}

/** 貼進 Moblin 的文字小工具，它就會自己換成當時的內容。 */
const OWN = '{city} {conditions} {temperature}\n{speed}  {distance}\n{subtitles}';

/** asked：OBS 的場景檔。got：換頁之前已經拿到的那一份，見 app.js。 */
export function guide(root, ctx, asked, got) {
  const { feed, go } = ctx, pick = remembered();
  if (['pc', 'agent'].includes(ctx.spot)) pick.pc = me.mode === 'relay' ? 'out' : mine();   // 按了「設定 OBS」過來的：上次選的是別的，也要看得到電腦的步驟
  if (ctx.spot === 'watch') pick.pc = 'no';
  const trial = me.guest, later = () => el('p', 'note', T.locked);         // 還不能直播的人：每一步都看得到，但是拿不到任何碼，也不要他們先貼金鑰
  if (trial && pick.pc === 'cn') pick.pc = 'no';
  let phone = null, pc = null, eye = null, hand = null, full = true, testing = null;       // 這次產生的碼，只在這一頁的記憶體裡
  let sorting = false, sorted = null;                                       // 「想用自己原本的場景嗎？」打開了沒有，和重新整理它的方法
  let mending = ctx.spot === 'agent';                                      // 修復步驟打開了嗎。場景檔晚一點才拿到，那時候會整個重畫，不能自己收起來

  const pickers = el('section', 'pickers'), way = el('section', 'path'), steps = el('ol', 'steps'), faq = el('section', 'faq'), jump = el('button', 'quiet', T.faq);
  jump.type = 'button';
  jump.onclick = () => faq.scrollIntoView({ block: 'start' });
  root.className = 'guide';
  root.append(el('div', 'lead', el('h2', '', T.help), el('p', '', T.helpNote[0], jump, T.helpNote[1])), pickers, way, steps, faq);

  const store = () => { try { localStorage.setItem('pick', JSON.stringify(pick)); } catch { /* 不給存就算了 */ } };
  const offered = (k, { cn, ...rest }) => (k === 'pc' && !trial ? { ...rest, cn } : rest);      // 電腦打不開 Twitch 的走法，不給還沒審核過的人看
  const asks = Object.fromEntries(Object.entries(T.pick).map(([k, [label, values]]) => [k, radios(label, offered(k, values), pick[k], v => {
    pick[k] = v;
    store();
    if (k === 'ph') suit(v);
    draw();
  }, LOOK[k])]));
  // 上面是設備；下面是調校，大多數人用不到，所以收起來。上次選過的話就打開，才看得到選了什麼。最上面一行寫現在選了哪些，往下選的時候也看得到
  const { net, lat, fps, fmt, ...usual } = asks, sum = el('p', 'sum'), extra = el('small'), more = el('details', '', el('summary', '', el('span', '', T.extra, ' ', extra)), el('div', 'deep', net, lat, fps, fmt));
  more.open = pick.net !== 'one' || pick.lat !== '3' || pick.fps !== '30' || pick.fmt !== 'avc';
  pickers.append(sum, ...Object.values(usual), more);

  /** 一個步驟。換了選項才多出來的、內容不一樣的，會亮一下。 */
  function step([title, body], ...more) {
    const li = el('li', 'g', el('h3', '', title), Array.isArray(body) ? el('ul', 'do', ...body.map(x => el('li', '', x))) : el('p', '', body), ...more), key = title + body;
    now.steps.add(key);
    if (was && !was.steps.has(key)) li.classList.add('new');
    steps.append(li);
    return li;
  }

  /** 產生碼之前先取個名字，之後在設定裡才分得出是哪一台。 */
  function named(preset, text, make) {
    const label = input('text', preset, 40);
    return [el('label', 'f', T.label, label), btn('small main', text, async () => { await make(label.value.trim() || preset); draw(); })];
  }

  function phoneStep(app, two, q) {
    const ios = app === 'ios', li = step([T.g.imp[0], T.g.imp[ios ? 1 : 2]]);
    if (trial) {
      li.append(later());
      return li;
    }
    if (!phone) {
      li.append(...named(T.phoneName, T.make, async label => { phone = await call('/api/me/device', { label }); }));
      return li;
    }
    const { bond } = phone, srt = { ...phone.srt, latency: WAITS[pick.lat][0] }, link = importing(app, { ...phone, srt }, q, two, T.streams, pick.own), here = ios ? /iphone/i : /android/i;
    if (ios) {
      const box = input('checkbox');
      box.checked = pick.own;
      box.onchange = () => {
        pick.own = box.checked;
        store();
        draw();
        steps.querySelector('.tick input').focus({ preventScroll: true });     // 整個重畫了，用鍵盤的人要留在原處
      };
      li.append(el('label', 'tick', box, T.keep[0]), el('p', 'note', T.keep[pick.own ? 2 : 1]));
    }
    li.append(open(fill(T.openApp, { name: APPS[app][0] }), link));
    if (!ios) li.append(btn('small', T.copyLink, async () => { if (await copy(link)) toast(T.copied); }), el('p', 'note', T.paste[app]));
    li.append(el('p', 'note', T.once), scan(T.scan, link, !here.test(navigator.userAgent)));
    if (!ios) li.append(el('details', '', el('summary', '', T.typeIn), copyable([[T.field.url, two ? bond : srt.url], [T.field.streamid, srt.streamid], [T.field.passphrase, srt.passphrase], [T.field.latency, srt.latency]]), el('p', 'note', fill(T.typeNote, q))));
    return li;
  }

  function pcStep(template, via) {
    const li = step(template || trial ? T.g.obs : T.g.obs0);
    if (trial) {
      li.append(later());
      return li;
    }
    if (!pc) {
      const box = input('checkbox');
      box.checked = full;
      box.onchange = () => { full = box.checked; };
      li.append(el('label', 'tick', box, T.fullPc), ...named(T.pcName, T.makePc, async label => {
        pc = await call('/api/me/obs', { label, full, via });
        await load();                                // 走法已經跟著改了
        feed.ask();
      }));
      return li;
    }
    const given = { ...pc, pull: via ? paced(pc.pull, WAITS[pick.lat][1]) : pc.pull };
    const by = [copyable(['pull', 'agent', 'overlay'].map(k => [T.field[k], given[k], T.fieldNote[k]])), el('p', 'note', T.sceneNames)];
    if (template) li.append(btn('small main', T.download, async () => save('irl-obs.json', filled(template, given, lang() === 'cn'))), el('details', '', el('summary', '', T.byHand), ...by));
    else li.append(...by);
    li.append(el('p', 'note', T.obsLog));
    return li;
  }

  /** 「直播」頁說控制頁沒有連上的時候，怎麼修。只補控制頁的網址，其他設定都不動，所以直播中也可以。 */
  function mendBox() {
    const [title, does] = T.mend, box = el('details', '', el('summary', '', title), el('ol', 'do', ...does.map(x => el('li', '', x))));
    box.open = mending;
    box.ontoggle = () => { mending = box.open; };
    box.append(...(hand ? [copyable([[T.field.agent, hand.agent]]), el('p', 'note', T.mendOnce)] : [btn('small', T.mendDo, async () => { hand = await call('/api/me/obs', { label: T.pcName, agent: true }); draw(); })]));
    return box;
  }

  /** OBS 的每個場景什麼時候會出現、誰決定。第一個是自動的，跟它一樣的都標出來。 */
  function sceneStep() {
    const [title, note, more] = T.g.scenes;
    step([title, note], el('ul', 'when', ...T.scenes.map(([name, who, when], i, [[, auto]]) => el('li', '', el('b', '', name), el('span', who === auto ? 'tag on' : 'tag', who), el('p', '', when)))), el('ul', 'do', ...more.map(x => el('li', '', x))), ownScenes());
  }

  /** 用自己原本的場景：每一種情況要切到哪一個。OBS 連上之後，才知道有哪些場景。 */
  function ownScenes() {
    const M = T.mine, body = el('div'), box = el('details', '', el('summary', '', M.title), el('p', 'note', M.note), trial ? later() : body, el('p', 'note', M.both));
    const show = ({ all, now, mine: own }) => body.replaceChildren(...(!all ? [el('p', 'note', M.wait)] : [el('div', 'uses', ...USES.map((use, i) => {
      const lost = now[use] ? '' : own[use] || '';                 // 選過，可是 OBS 裡找不到了
      return choose(T.scene[use], [['', M.off], ...(lost && [[lost, fill(M.lost, { name: lost })]]), ...all.map(name => [name, name])], now[use] || lost, async name => {
        show(await call('/api/me/scenes', { [use]: name }));
        body.querySelectorAll('select')[i].focus({ preventScroll: true });       // 整個重畫了，用鍵盤的人要留在原處
        toast(T.saved);
      });
    })), ...(now.live ? [] : [el('p', 'note', fill(M.need, { live: T.scene.live }))])]));
    let last = null;
    sorted = async () => {
      const on = Boolean(feed.state && feed.state.agent);
      if (trial || !box.open || on === last) return;
      last = on;
      try { show(await call('/api/me/scenes')); } catch { last = null; }     // 剛好連不到的話，下次有消息時再問
    };
    box.open = sorting;
    box.ontoggle = () => { sorting = box.open; last = null; sorted(); };
    return box;
  }

  /** 電腦打不開 Twitch：OBS 的畫面送回中繼站，要改「串流」和「輸出」。 */
  function backStep(q) {
    step(T.g.push, ...(pc && pc.push ? [copyable([[T.field.push, paced(pc.push, WAITS[pick.lat][1])]]), el('p', 'note', T.pushOnce)] : [el('p', 'note', T.pushWait)]));
    step(worded(T.g.out, q), el('p', 'note', T.outNote));
  }

  /** 只用手機直播，也可以在電腦上看手機的畫面。不會改直播方式，直播中也能加。 */
  function watchStep() {
    const li = step(T.g.watch);
    if (trial) li.append(later());
    else if (eye) li.append(copyable([[T.field.pull, eye.pull]]), el('p', 'note', T.watchOnce));
    else li.append(btn('small', T.makeWatch, async () => { eye = await call('/api/me/obs', { label: T.watchName, watch: true }); draw(); }));
    return li;
  }

  function testStep() {
    const list = el('ul', 'checks'), doing = el('div'), mode = MODES[pick.pc], obs = mode === 'obs';      // OBS 自己送到 Twitch 的話，這裡試不到最後一段
    const li = step([T.g.test[0], T.g.test[{ relay: 1, obs: 2, via: 3 }[mode]]], list, doing);
    if (trial) li.append(later());
    testing = () => {
      if (trial) return;
      const s = feed.state;
      if (!s) return;
      const right = s.mode === mode, on = s.air === 'on', found = checks(s, T), good = found.every(c => c.mark === 'ok'), can = passable(found);
      list.hidden = !right || (!obs && s.air !== 'trial');
      if (!list.hidden) keep(list, found, () => checklist(s));
      keep(doing, [right, s.air, good, can, me.target, mode], () => {
        if (on) return btn('small', T.done, () => go('live'));
        if (!right) return [el('p', 'note', T.wrongMode), btn('small main', T.useThis, () => through(mode, feed))];
        if (obs) return good ? btn('small main', T.done, () => go('live')) : null;
        if (s.air !== 'trial') return btn('small main', T.startTest, async () => (me.target ? act('trial', ctx) : go('help', 'key')));
        const finish = btn('small main', T.act.tried, async () => { await act('tried', ctx); go('live'); });
        finish.disabled = !can;
        return [finish, btn('small', T.act.untrial, () => act('untrial', ctx))];
      });
    };
    return li;
  }

  let template = got && JSON.stringify(got), was = null, now = null;       // 上一次和這一次畫了哪些站、哪些步驟
  function draw() {
    const ios = pick.ph === 'ios', pcs = pick.pc !== 'no', via = pick.pc === 'cn', obs = pick.pc === 'out', cam = pick.cam, two = pick.net === 'two', any = cam === 'none' && !two, at = {};
    const app = ios ? 'ios' : any ? pick.app : 'iw';           // Android 上只有 IRLwhatever 能接 DJI、GoPro，也只有它能同時用兩個網路（docs/decisions.md 的「聚合」）
    const q = quality(pick.fps, pcs ? pick.fmt : 'avc');       // Twitch 只收 H.264。有電腦的話，OBS 會重新編碼
    if (two && pick.lat === '1') pick.lat = '2';               // 兩個網路的封包要排好順序，1 秒來不及
    for (const i of lat.querySelectorAll('input')) {
      i.checked = i.value === pick.lat;
      i.parentElement.hidden = two && i.value === '1';
    }
    asks.app.hidden = ios || !any;
    fmt.hidden = !pcs;
    extra.textContent = Object.entries(T.extras).filter(([k]) => !asks[k].hidden).map(([, x]) => x).join('、');
    was = now;
    now = { stops: new Set(), legs: new Set(), steps: new Set() };
    steps.replaceChildren();
    faq.replaceChildren(el('h2', '', T.faq), ...T.qa.filter(([, , only]) => only !== 'cn' || !trial).map(([q, a, only]) => el('details', '', el('summary', '', q), el('p', 'note', a), only === 'cmds' ? commands(pcs) : only === 'clock' ? outside(T.clock.open, '/clock') : '')), me.contact ? reach(T.report[1], me.contact) : '');
    const names = [...(cam === 'none' ? [] : [[cam === 'dji' ? 'DJI' : 'GoPro', 'RTMP']]), [T.pick.ph[1][pick.ph], two ? 'SRTLA' : 'SRT'], [T.stop3.relay, pcs ? 'SRT' : 'RTMPS'],
      ...(pcs ? [['OBS', via ? 'SRT' : 'RTMPS']] : []), ...(via ? [[T.stop3.relay, 'RTMPS']] : []), ['Twitch']];
    // 網路和延遲改過才寫
    const items = [T.short[pick.pc], T.pick.ph[1][pick.ph], !ios && APPS[app][0], cam !== 'none' && names[0][0], two && T.pick.net[1].two, pick.lat !== '3' && fill(T.short.lat, { n: pick.lat }), `${q.fps} FPS`, q.codec];
    sum.replaceChildren(el('span', '', T.sum), ...items.filter(Boolean).map(x => el('b', '', x)));
    const route = el('ol', names.length > 4 ? 'route long' : 'route', ...stops(names.map(([name]) => ({ name, val: '', s: 'way' })), names.map(([, by]) => by && 'way')));
    route.dataset.n = names.length;
    [...route.children].forEach((li, i) => {
      const [name, by] = names[i], leg = li.querySelector('.leg'), here = name + names.slice(0, i).filter(([x]) => x === name).length, line = `${name} ${by} ${(names[i + 1] || [])[0]}`;      // 中繼站可能有兩站
      now.stops.add(here);
      li.classList.toggle('new', Boolean(was && !was.stops.has(here)));
      if (!leg) return;
      leg.append(el('em', '', by));
      now.legs.add(line);
      leg.classList.toggle('new', Boolean(was && !was.legs.has(line)));
    });
    const notes = [two && !ios && cam === 'none' && T.netApp, via && fill(T.pcCn, q), obs && me.region === 'cn' && T.pcOutCn, pick.lat !== '3' && T.fast, pick.lat !== '3' && via && T.fastPc, two && T.fastTwo, q.fps === '60' && T.fps60, q.format === 'hevc' && T.hevc].filter(Boolean);
    way.replaceChildren(el('h2', '', T.way), route, ...notes.map(x => el('p', 'note', x)));

    step(T.g[app], outside(T.getApp, APPS[app][1]), ios || app === 'irlpro' ? null : el('p', 'note', T.untested));      // IRL Pro 有使用者用真的手機播過
    if (!obs) at.key = step(T.g.key, trial ? later() : target(draw));
    at.phone = phoneStep(app, two, q);
    if (!ios) {
      step([T.tune[0], fill(T.tune[1][app], q)]);
      step(T.g.bat);
    }
    if (two) step(T.g[ios ? 'neti' : 'neta'], cam === 'none' ? null : el('p', 'note', T.netCam));
    if (cam !== 'none') step(T.g[cam + (ios ? 'i' : 'a')]);
    if (pcs) at.pc = pcStep(template, via);
    if (pcs && !trial) at.pc.append(at.agent = mendBox());
    if (via) backStep(q);
    if (obs && q.fps === '60') step(T.g.obs60);
    if (ios) step(worded(T.g.pre, q));
    testStep();
    if (obs) at.key = step(T.g.key2, trial ? later() : target(draw));
    step(worded(via ? T.g.howv : obs ? T.g.howo : ios ? T.g.how : T.g.howa, { panel: fill(T.panel[ios && pick.own ? 1 : 0], { host: location.host }) }));
    if (pcs) sceneStep();
    else step(T.g.brb);
    step(me.follow ? T.g.more : T.g.more0, btn('small', T.toFeat, () => go('feat')), ios && !pcs && el('details', '', el('summary', '', T.own[0]), el('p', 'note', T.own[1]), copyable([[T.own[2], OWN]])));
    if (!pcs) at.watch = watchStep();
    testing();
    if (ctx.spot && at[ctx.spot]) at[ctx.spot].scrollIntoView({ block: 'start' });
    ctx.spot = '';
  }

  draw();
  // 拿不到場景檔的範本時，改成列出三個網址讓人自己加
  if (asked && !got) asked.then(t => { template = JSON.stringify(t); if (pick.pc !== 'no' && !pc) { now = null; draw(); } }).catch(() => {});
  const off = feed.listen(() => { testing(); if (sorted) sorted(); });
  return off;
}

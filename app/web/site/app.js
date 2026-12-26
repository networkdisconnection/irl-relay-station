// 進入點：先看網址是哪一種連結，再看有沒有登入，然後在四個頁籤之間切換。
import { $, api, btn, busy, complain, dialog, el, keep, Problem, renew, say, svg, toast } from './dom.js';
import { Feed } from './feed.js';
import { call, load, me, whenOut } from './session.js';
import { chosen, fill, guess, lang, speak, T } from './text.js';

const VIEWS = {
  live: async () => (await import('./live.js')).live, feat: async () => (await import('./features.js')).features,
  help: async () => (await import('./guide.js')).guide, set: async () => (await import('./settings.js')).settings };
/** 還不能直播的人：「直播」換成示範，「設定」換成申請。 */
const TRIAL = { live: async () => (await import('./demo.js')).demo, feat: VIEWS.feat, help: VIEWS.help, ask: async () => (await import('./apply.js')).apply };
const NEWS = 30_000;                                 // 多久看一次申請有沒有消息
const page = $('page'), enter = () => import('./enter.js'), DOORS = { '/join': 'signUp', '/forgot': 'forgot' };      // 沒登入時才有的頁面
const ctx = { feed: null, go, reload, spot: '' };
const hint = el('section', 'hint');
let close = null, turn = 0, at = '', news = 0;

/** 左上角是這個網站，右邊是登入的人。暱稱是使用者自己取的，前面放一個人像，才不會被當成網站在說現在的狀況。 */
function heading() {
  $('name').replaceChildren(T.brand[0], el('span', 'wide', ` ${T.brand[1]}`));
  document.title = T.brand.join(' ');
  $('who').hidden = !me;
  if (!me) return;
  const face = svg('svg', { viewBox: '0 0 24 24', 'aria-hidden': 'true' });
  svg('circle', { cx: 12, cy: 12, r: 11, fill: 'none', stroke: 'currentColor', 'stroke-width': 2 }, face);
  svg('path', { d: 'M12 13.2a3.7 3.7 0 1 0 0-7.4 3.7 3.7 0 0 0 0 7.4zM5.2 19.4a7.6 7.6 0 0 1 13.6 0A9.9 9.9 0 0 1 12 22a9.9 9.9 0 0 1-6.8-2.6z', fill: 'currentColor' }, face);
  $('who').replaceChildren(face, el('span', '', me.nick));
  $('who').title = fill(T.you, me);
}

/** 還不能直播的人，每一頁最上面都看得到申請到哪裡了。 */
function progress() {
  if (!me.guest) return;
  const { ask } = me, how = !ask ? 'new' : ask.answer === 'no' ? 'no' : 'wait', [title, text] = T.trial[how], there = how === 'wait' || at === 'ask';
  hint.dataset.tone = how === 'no' ? 'care' : 'rest';
  keep(hint, [title, ask, there, me.email], () => [el('p', '', el('strong', '', title), el('br'), text, how === 'wait' && me.email && fill(T.trial.mail, me), ...(ask && ask.reason ? [el('br'), fill(T.reason, ask)] : [])), there || btn('small main', T.apply, () => go('ask'))].filter(x => x !== true));
  if (page.firstChild !== hint) page.prepend(hint);
}

/** 換一頁。spot：打開之後要捲到哪裡。 */
function go(tab, spot = '') {
  ctx.spot = spot;
  if (location.hash === `#${tab}`) render();
  else location.hash = tab;
}

/** 設定改過之後，重新讀自己的資料，再把這一頁重畫。 */
async function reload() {
  await load();
  render();
}

async function render() {
  if (renew(ctx.feed.build)) return;                 // 中繼站更新過了：換頁的時候，順便換成新的
  const views = me.guest ? TRIAL : VIEWS, mine = ++turn, hash = location.hash.slice(1), tab = Object.hasOwn(views, hash) ? hash : 'live', root = el('div');
  at = tab;
  if (close) close();
  close = null;
  heading();
  $('out').hidden = $('tabs').hidden = false;
  $('out').textContent = T.out;
  $('tabs').replaceChildren(...Object.keys(views).map(k => {
    const b = el('button', '', T.tabs[k]);
    b.type = 'button';
    b.onclick = () => go(k);
    if (k === tab) b.setAttribute('aria-current', 'page');
    return b;
  }));
  page.replaceChildren(root);
  progress();
  try {
    const view = me.scope === 'full' || tab === 'live' ? await views[tab]() : (await enter()).unlock;
    if (mine !== turn) return;                       // 載入的時候又換頁了
    close = view(root, ctx) || null;
  } catch (e) {
    if (mine === turn) trouble(root, e);
  }
}

function trouble(root, e) {
  console.error(e);
  const [text, again] = T ? [e instanceof Problem ? say.words(e) : T.unloaded, T.retry] : ['頁面沒有載入完成，請再試一次。页面没有加载完成，请再试一次。', '↻'];      // 連文字都沒載到
  root.replaceChildren(el('section', '', el('p', '', text), btn('small', again, () => location.reload())));
}

/** 只註冊、還不能直播的人：用示範的資料，偶爾看看申請有沒有消息。 */
async function trial() {
  const { Demo } = await import('./demo.js');
  ctx.feed = new Demo(me.build);
  ctx.feed.start();
  remember('trial', me.login);
  render();
  clearInterval(news);
  news = setInterval(look, NEWS);
  document.addEventListener('visibilitychange', look);      // 切回來看的時候，馬上就知道
}

async function look() {
  if (document.hidden || !ctx.feed || !me.guest) return;
  try {
    await load();
  } catch (e) {
    if (e.status === 401) outside();                 // 網路不好的話，下次再看
    return;
  }
  if (!me.guest) return location.reload();           // 申請通過了，換成完整的網站
  if (!ctx.feed) return;                             // 等的時候已經登出了
  ctx.feed.build = me.build;
  if (at === 'live' && renew(me.build)) return;
  progress();
}

function remember(k, v) {
  try {
    const was = localStorage.getItem(k);
    if (v) localStorage.setItem(k, v); else localStorage.removeItem(k);
    return was;
  } catch { return null; }                           // 不給存的瀏覽器
}

/** 登入以後。 */
function inside() {
  if (me.guest) return trial();
  ctx.feed = new Feed(outside);
  // 停在「直播」的人不一定會換頁，所以馬上換成新的。其他頁可能有填到一半的東西，或只顯示一次的設定，等換頁再換
  ctx.feed.listen(m => { if (m && m.build && at === 'live') renew(m.build); });
  ctx.feed.start();
  render();
  // 上次來的時候還在等申請：第一次看到完整的網站，說明接下來要做什麼
  if (remember('trial') === me.login) dialog(T.welcome[0], el('p', '', T.welcome[1]), [[T.toGuide, true, 'main']]).then(() => go('help'));
}

/** 沒登入，或剛被登出。 */
async function outside() {
  turn++;
  clearInterval(news);
  if (close) close();
  if (ctx.feed) ctx.feed.stop();
  close = ctx.feed = null;
  language(outside);                                 // 換語言時，重畫的是登入頁，不是剛才那一頁
  $('out').hidden = $('tabs').hidden = $('who').hidden = true;
  const root = el('div');
  page.replaceChildren(root);
  const views = await enter();
  if (root.isConnected) close = views[DOORS[location.pathname] || 'login'](root, start);
}

function language(redraw) {
  const b = $('lang');
  b.hidden = false;
  b.textContent = T.other;
  heading();
  b.onclick = () => busy(b, async () => {
    const next = lang() === 'cn' ? 'tw' : 'cn';
    chosen(next);
    await speak(next);
    toast('');                                       // 還沒消失的提示是上一種語言
    // 浮層也跟著換。先存好再重畫：城市的名稱是中繼站照這個設定給的。網路慢的話不等，之後會自己更新
    if (me && me.scope === 'full' && !me.guest) await Promise.race([call('/api/me/settings', { lang: next }).catch(complain), new Promise(ok => { setTimeout(ok, 1500); })]);
    language(redraw);
    redraw();
  });
}

async function start() {
  try {
    await load();
  } catch (e) {
    if (e instanceof Problem && e.status === 401) return outside();
    throw e;
  }
  if (DOORS[location.pathname]) return location.replace('/');      // 已經登入了
  await speak(chosen() || me.settings.lang || guess());
  if (me.scope === 'full' && me.settings.lang === null) call('/api/me/settings', { lang: lang() }).catch(() => {});      // 管理員直接允許的人：浮層也用這種中文
  language(render);
  inside();
}

/** Moblin 裡的瀏覽器第一次打開：用一次性的碼登入，再換成沒有碼的網址，讓 Moblin 記住。 */
async function phone(code) {
  const now = await api('/api/me').catch(() => null);
  if (!now || now.scope !== 'full') {
    try {
      await api('/api/phone', { code });
    } catch (e) {
      if (!now && e.code === 'offline') throw e;     // 碼還沒用掉，等網路好了再試
    }
  }
  location.replace('/');
}

async function main() {
  await speak(guess());
  const code = location.hash.slice(1), kind = { '/i': 'invite', '/r': 'reset' }[location.pathname];
  if (location.pathname === '/m') return phone(code);
  if (kind) {
    const show = async () => {
      const root = el('div');
      page.replaceChildren(root);
      (await enter()).link(root, kind, code);
    };
    language(show);
    return show();
  }
  $('out').onclick = async () => {
    try {
      await call('/api/me/logout', {});
      location.replace('/');
    } catch (e) { complain(e); }
  };
  whenOut(outside);
  addEventListener('hashchange', () => { if (me && ctx.feed) render(); });
  await start();
}

main().catch(e => {
  const root = el('div');
  page.replaceChildren(root);
  trouble(root, e);
});

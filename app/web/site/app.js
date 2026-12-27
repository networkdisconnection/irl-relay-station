// 進入點：先看網址是哪一種連結，再看有沒有登入，然後在四個頁籤之間切換。
import { $, api, btn, busy, complain, dialog, el, keep, Problem, renew, say, svg, toast } from './dom.js';
import { Feed } from './feed.js';
import { call, load, me, whenOut } from './session.js';
import { chosen, fill, guess, lang, learn, speak, T } from './text.js';

let scenes = null;                                    // OBS 的場景檔，拿過一次就留著
/** 每一頁：程式在哪裡、叫什麼，和打開之前要先拿的資料。 */
const VIEWS = {
  live: [() => import('./live.js'), 'live'],
  feat: [() => import('./features.js'), 'features', () => Promise.all([call('/api/me/features'), me.guest || load()]).then(([d]) => d)],
  help: [() => import('./guide.js'), 'guide', () => (me.guest ? null : (scenes ||= api(new URL('./obs-template.json', import.meta.url)).catch(e => { scenes = null; throw e; })))],
  set: [() => import('./settings.js'), 'settings', () => call('/api/me/keys')] };
const enter = () => import('./enter.js'), LOCKED = [enter, 'unlock'], DOORS = { '/join': 'signUp', '/forgot': 'forgot' };      // 沒登入時才有的頁面
/** 還不能直播的人：「直播」換成示範，「設定」換成申請。 */
const TRIAL = { live: [() => import('./demo.js'), 'demo'], feat: VIEWS.feat, help: VIEWS.help, ask: [() => import('./apply.js'), 'apply'] };
const NEWS = 30_000;                                 // 多久看一次申請有沒有消息
const LONG = 800;                                    // 毫秒。換頁之前最多等資料這麼久，再慢就先換過去，那一頁自己會補上
const page = $('page'), ctx = { feed: null, go, reload, spot: '' }, hint = el('section', 'hint');
let close = null, turn = 0, at = '', news = 0;
let book = null, told = null, redraw = null;         // 選好、還沒換上去的語言；還沒登入時中繼站說的；換語言時要重畫哪一種頁面

/** 等一下，但是不會一直等。沒等到，或是出錯了，就是 null。 */
async function soon(work, ms = LONG) {
  let got = null;
  await Promise.race([work.then(x => { got = x; }, () => {}), new Promise(ok => { setTimeout(ok, ms); })]);
  return got;
}

/** 換上新的一頁。要等的都等完了才呼叫，從頭到尾不停下來，所以看不到空白，也不會看到一半新的、一半舊的。views：登入以後才有的頁籤。 */
function put(draw, views) {
  const root = el('div');
  if (close) close();
  close = null;
  if (book) {
    speak(book);
    book = null;
    toast('');                                       // 還沒消失的提示是上一種語言
  }
  heading(views);
  page.replaceChildren(root);
  page.removeAttribute('aria-busy');
  try { close = draw(root) || null; } catch (e) { trouble(root, e); }
}

/** 頁籤底下的那條線，按了馬上就移過去。 */
function mark(tab) {
  for (const b of $('tabs').children) { if (b.dataset.tab === tab) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current'); }
}

/** 左上角是這個網站，右邊是登入的人。暱稱是使用者自己取的，前面放一個人像，才不會被當成網站在說現在的狀況。 */
function heading(views) {
  $('name').replaceChildren(T.brand[0], el('span', 'wide', ` ${T.brand[1]}`));
  document.title = T.brand.join(' ');
  $('lang').textContent = T.other;
  $('lang').hidden = false;
  $('who').hidden = $('out').hidden = $('tabs').hidden = !views;
  if (!views) return;
  $('out').textContent = T.out;
  keep($('tabs'), [lang(), Object.keys(views)], () => Object.keys(views).map(k => {      // 沒有變就不重做，用鍵盤的人才不會每次都要從頭來
    const b = el('button', '', T.tabs[k]);
    b.type = 'button';
    b.dataset.tab = k;
    b.onclick = () => go(k);
    b.onpointerenter = () => views[k][0]().catch(() => {});                              // 滑鼠移過來就先載入
    return b;
  }));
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
  return render(true);
}

/** 畫網址上寫的那一頁。先準備好再換過去，舊的那一頁會留到那時候。stay：還是同一頁，停在原本捲到的地方。 */
async function render(stay = false) {
  if (renew(ctx.feed.build)) return;                 // 中繼站更新過了：換頁的時候，順便換成新的
  const views = me.guest ? TRIAL : VIEWS, mine = ++turn, hash = location.hash.slice(1), tab = Object.hasOwn(views, hash) ? hash : 'live', { feed } = ctx;
  const [bring, name, ask] = me.scope === 'full' || tab === 'live' ? views[tab] : LOCKED, work = ask && ask();
  let draw, off;
  mark(tab);
  page.setAttribute('aria-busy', 'true');
  try {
    const [view, got] = await Promise.all([bring(), work && soon(work), feed.state || soon(new Promise(ok => { off = feed.listen(m => m && ok()); }))]);
    draw = root => view[name](root, ctx, work, got);
  } catch (e) { draw = root => trouble(root, e); }
  if (off) off();
  if (mine !== turn) return;                         // 等的時候又換頁了
  // 換了一頁就回到開頭。頁籤已經在最上面的話，就停在那裡，不要從滑鼠底下跳開。清空之後才讀的話，瀏覽器已經把位置歸零了
  const top = stay ? scrollY : Math.min(scrollY, $('tabs').offsetTop), jump = ctx.spot;
  redraw = render;
  at = tab;
  put(root => {
    mark(tab);
    progress();
    return draw(root);
  }, views);
  if (!jump) requestAnimationFrame(() => scrollTo(0, top));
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
  clearInterval(news);
  news = setInterval(look, NEWS);
  document.addEventListener('visibilitychange', look);      // 切回來看的時候，馬上就知道
  return render();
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
  const drawn = render();
  // 上次來的時候還在等申請：第一次看到完整的網站，說明接下來要做什麼
  if (remember('trial') === me.login) dialog(T.welcome[0], el('p', '', T.welcome[1]), [[T.toGuide, true, 'main']]).then(() => go('help'));
  return drawn;
}

/** 沒登入，或剛被登出。 */
async function outside() {
  const mine = ++turn;
  clearInterval(news);
  if (ctx.feed) {                                    // 剛被登出：剛才那一頁馬上收掉，不等登入頁
    ctx.feed.stop();
    ctx.feed = null;
    put(() => {});
  }
  let draw;
  try {
    const views = await enter();
    told ||= await views.door();
    draw = root => views[DOORS[location.pathname] || 'login'](root, start, told);
  } catch (e) { draw = root => trouble(root, e); }
  if (mine !== turn) return;
  redraw = outside;
  put(draw);
}

/** 右上角換語言。文字先載好，等整頁換過去的時候一起換（put），中間不會有一半是另一種。 */
async function turnLanguage() {
  const next = lang() === 'cn' ? 'tw' : 'cn';
  book = await learn(next);
  chosen(next);
  // 浮層也跟著換。先存好再重畫：城市的名稱是中繼站照這個設定給的。網路慢的話不等，之後會自己更新
  if (ctx.feed && me.scope === 'full' && !me.guest) await soon(call('/api/me/settings', { lang: next }).catch(complain), 1500);
  await redraw(true);
}

/** 看是誰，再決定去哪一頁。asked：一打開就先問了的那一次。 */
async function start(asked = load()) {
  try {
    await asked;
  } catch (e) {
    if (!(e instanceof Problem) || e.status !== 401) throw e;
    told = e.more;
    return outside();
  }
  told = null;                                       // 之後被登出的話，再問一次：開不開放註冊可能已經改了
  if (DOORS[location.pathname]) return location.replace('/');      // 已經登入了
  const mine = chosen() || me.settings.lang || guess();
  if (mine !== lang()) book = await learn(mine);
  if (me.scope === 'full' && me.settings.lang === null) call('/api/me/settings', { lang: mine }).catch(() => {});      // 管理員直接允許的人：浮層也用這種中文
  return inside();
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
  const code = location.hash.slice(1), kind = { '/i': 'invite', '/r': 'reset' }[location.pathname], who = kind || location.pathname === '/m' ? null : load();
  if (who) who.catch(() => {});                      // 跟文字一起要，少等一趟。出錯的話，下面的 start 會處理
  speak(await learn(guess()));
  if (location.pathname === '/m') return phone(code);
  $('lang').onclick = () => busy($('lang'), turnLanguage);
  if (kind) {
    redraw = async () => put(await (await enter()).link(kind, code));
    return redraw();
  }
  $('out').onclick = async () => {
    try {
      await call('/api/me/logout', {});
      location.replace('/');
    } catch (e) { complain(e); }
  };
  whenOut(outside);
  addEventListener('hashchange', () => { if (me && ctx.feed) render(); });
  await start(who);
}

main().catch(e => {
  const root = el('div');
  page.replaceChildren(root);
  trouble(root, e);
});

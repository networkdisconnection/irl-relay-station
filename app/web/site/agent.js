// OBS 控制頁：放在 OBS 的瀏覽器來源裡（/agent#控制碼），往外連到中繼站，收到指令就切場景、開播、下播。
// 用的是 OBS 給網頁的 window.obsstudio，不開 obs-websocket，也讀不到 Twitch 的金鑰。
import { $, renew } from './dom.js';
import { Link } from './link.js';

const obs = window.obsstudio, code = location.hash.slice(1);
const WORDS = {
  tw: {
    on: '已連上中繼站', off: '連不到中繼站，正在重試', taken: '目前由另一個 OBS 控制。如果要改用這一台，請在這個來源按「重新整理」。', dead: '這個網址已經失效，請到「懶人包」重新產生。',
    plain: '請把這個網址加到 OBS 的瀏覽器來源，在一般的瀏覽器裡打開不會有作用。', 5: '可以從網站切換場景、開始和結束直播。', 4: '可以從網站切換場景，但開始和結束直播要在電腦上操作。',
    0: '權限不足。請在這個來源的屬性，把「頁面權限」改成「對 OBS 有完整存取權限」。', missing: '找不到這些場景，所以無法切換：' },
  cn: {
    on: '已连上中转站', off: '连不到中转站，正在重试', taken: '目前由另一个 OBS 控制。如果要改用这一台，请在这个源点“刷新”。', dead: '这个网址已经失效，请到“懒人包”重新生成。',
    plain: '请把这个网址加到 OBS 的浏览器源，在一般的浏览器里打开不会有作用。', 5: '可以从网站切换场景、开播和下播。', 4: '可以从网站切换场景，但开播和下播要在电脑上操作。',
    0: '权限不足。请在这个源的属性，把“页面权限”改成“OBS 的完全访问权限”。', missing: '找不到这些场景，所以无法切换：' } };

let hello = null, skew = 0, heard = Date.now(), reached = heard, probed = 0, told = 0, why = 'off', may = true;
let state = { t: 'obs', level: 0, scenes: [], scene: '', streaming: false };
/**
 * 為什麼沒在串流，要靠 OBS 的事件才知道。被叫停的話，它先說「正在停止」，再說「停止了」；自己出錯停下來的，只會說「停止了」。
 * end：asked＝有人按了停止，told＝中繼站叫它停的，broke＝它自己停的，start＝正在開始，''＝這一頁沒看到。
 */
let end = '', ours = false, begun = 0, since = 0;

/** 問 OBS 一件事。沒有權限時 OBS 會回 null；它忙不過來，一秒內沒有回答的話是 undefined。 */
const ask = name => new Promise(done => {
  setTimeout(done, 1000);
  try { obs[name](done); } catch { done(null); }
});

/** 看 OBS 現在的樣子，報給中繼站。每 5 秒一次，有變化時馬上報。 */
async function tell() {
  told = Date.now();
  const said = await Promise.all(['getControlLevel', 'getStatus', 'getCurrentScene', 'getScenes'].map(ask));
  if (said.includes(undefined)) {                    // 沒有回答，不等於沒在串流。這次不報，馬上再問
    told = 0;
    return link.send({ t: 'busy' });
  }
  const [level, status, scene, scenes] = said, on = Boolean(status && status.streaming);
  if (end === 'start' && !on && Date.now() - begun > 60_000) end = 'broke';      // 連開始都沒辦法開始的話，OBS 不會再說什麼
  since = state.streaming && !on && !end ? since || Date.now() : 0;
  if (since && Date.now() - since < 3000) {          // 停了，但是還不知道是怎麼停的：OBS 的事件會晚一點點到，先等它
    told = 0;
    return link.send({ t: 'busy' });
  }
  state = { t: 'obs', level: level || 0, scenes: scenes || [], scene: scene ? scene.name : '', streaming: on, end };
  link.send(state);
  show();
}

function obey(m) {
  if (Date.now() + skew > m.until) return;           // 晚到的指令不做：那時候的情況可能已經不一樣了
  if (m.what === 'scene') obs.setCurrentScene(m.scene);
  else if (m.what === 'start' && end !== 'start') obs.startStreaming();        // 還在開始的時候不能再叫一次，OBS 會同時開兩條
  else if (m.what === 'stop') {
    ours = true;
    obs.stopStreaming();
  }
  told = 0;                                          // 做完 OBS 會發事件；沒發的話，一秒內再報一次
}

function take(m) {
  heard = Date.now();
  if (m.t === 'hello') {
    if (renew(m.build)) return;
    hello = m;
    skew = m.now - heard;
    told = 0;
  }
  why = 'on';
  if (m.t === 'ok') {
    may = m.alone;
    if (m.names) hello.names = m.names;              // 在網站上改了哪個場景做什麼用
  }
  if (m.t === 'do') obey(m);
  show();
}

const role = scene => Object.keys(hello.names).find(r => hello.names[r].includes(scene));

/**
 * 自己判斷：WebSocket 和 HTTPS 都連續失敗 15 秒，才切到「馬上回來」。
 * 只有一種失敗時不動，因為影像走另一條路，可能沒事。502、503 是後端在重開，機器還活著；520 以上是 Cloudflare 說整台都連不到。
 * OBS 的畫面會送回中繼站時（may 是 false）也不動，讓中繼站自己處理。
 */
async function alone() {
  probed = Date.now();
  try {
    const r = await fetch('/healthz', { cache: 'no-store', signal: AbortSignal.timeout(4000) }), back = Date.now() - reached > 8000;
    if (r.status < 520) reached = Date.now();
    if (r.ok && ['on', 'off'].includes(why)) {       // 連得到了，馬上接回去。剛恢復的話，卡在半路的那一條也不用等了
      if (back) link.drop(0);
      link.next = 0;
    }
  } catch { /* 連不到 */ }
  if (Date.now() - Math.max(heard, reached) < 15_000 || !may || !hello || !state.streaming || !['live', 'low'].includes(role(state.scene))) return;
  const brb = state.scenes.find(n => role(n) === 'brb');
  if (brb) obs.setCurrentScene(brb);
}

function show() {
  const W = WORDS[hello && hello.lang] || WORDS.tw;
  $('state').textContent = W[why];
  if (why !== 'on') return $('level').textContent = $('missing').textContent = '';
  $('level').textContent = W[state.level >= 5 ? 5 : state.level === 4 ? 4 : 0];
  const lang = hello.lang === 'cn' ? 1 : 0, missing = Object.values(hello.names).filter(names => names.length && !names.some(n => state.scenes.includes(n))).map(names => names[lang] || names[0]);
  $('missing').textContent = missing.length && state.level > 1 ? W.missing + missing.join('、') : '';
}

const link = new Link('/ws/agent', code, 12_000, take, number => {
  why = { 4001: 'dead', 4002: 'taken' }[number] || 'off';
  show();
  return { 4001: 60, 4002: Infinity }[number];       // 有另一個接手，就不要再連回去搶
});

if (obs && code) {
  for (const name of ['obsSceneChanged', 'obsSceneListChanged']) addEventListener(name, tell);
  const notes = {
    obsStreamingStarting() { end = 'start'; ours = false; begun = Date.now(); }, obsStreamingStarted() { end = ''; ours = false; },
    obsStreamingStopping() { end = ours ? 'told' : 'asked'; }, obsStreamingStopped() { if (!['told', 'asked'].includes(end)) end = 'broke'; },
  };
  for (const [name, note] of Object.entries(notes)) addEventListener(name, () => { note(); tell(); });
  new Worker(new URL('./tick.js', import.meta.url)).onmessage = () => {
    const t = Date.now();
    link.tick();
    if (t - told > 4900) tell();
    if (t - heard > 8000 && t - probed > 5000) alone();
  };
  show();
} else {
  why = 'plain';                                     // 在一般瀏覽器裡打開：不要連，不然會把 OBS 裡真正的那一頁擠掉
  show();
}

// 測延遲的時鐘。每一台裝置都跟中繼站對時，所以在哪裡打開都是同一個時間，電腦自己的時鐘不準也沒關係。
// 用手機拍它和旁邊的 Twitch，同一格畫面裡兩個時間差幾秒，觀眾看到的就晚幾秒。放在 OBS 裡時只有時間。
import { $, el } from './dom.js';
import { fill, guess, learn, speak, T } from './text.js';

const face = $('time'), note = el('p'), here = () => performance.timeOrigin + performance.now();
let skew = 0;

/** 問八次，用來回最快的那一次。誤差最多是來回時間的一半。 */
async function sync() {
  let best = null;
  for (let i = 0; i < 8; i++) {
    const a = here();
    try {
      const r = await fetch('/api/now', { cache: 'no-store', signal: AbortSignal.timeout(4000) }), { now } = await r.json(), b = here();
      if (Number.isFinite(now) && (!best || b - a < best.trip)) best = { trip: b - a, skew: now - (a + b) / 2 };
    } catch { /* 這一次不算 */ }
  }
  if (best) skew = best.skew;
  if (best || !skew) note.textContent = best ? fill(T.clock.ok, { n: Math.max(.01, Math.ceil(best.trip / 20) / 100) }) : T.clock.off;
  setTimeout(sync, best ? 60_000 : 5000);
}

function tick() {
  const t = new Date(here() + skew), text = `${t.toTimeString().slice(0, 8)}.${Math.floor(t.getMilliseconds() / 100)}`;
  if (face.textContent !== text) face.textContent = text;
  requestAnimationFrame(tick);
}

speak(await learn(guess()));
document.title = T.clock.title;
if (window.obsstudio) document.body.classList.add('obs');
else {
  note.textContent = T.clock.wait;
  $('how').append(note, el('ol', '', ...T.clock.how.map(x => el('li', '', x))), el('p', '', T.clock.obs));
}
tick();
sync();

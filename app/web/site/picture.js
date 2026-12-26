// 自己的「馬上回來」圖片。在這裡就畫成觀眾會看到的樣子，送出去的是畫素，不是圖檔：
// 照片裡的拍攝地點不會傳出去，伺服器也不用解開別人給的檔案。
import { btn, complain, dialog, el, Problem, toast } from './dom.js';
import { choose, radios } from './parts.js';
import { call, load, me } from './session.js';
import { T } from './text.js';

const SIZE = { landscape: [1920, 1080], portrait: [1080, 1920] };

/** 整張圖都看得到。比例不一樣時，空的地方用同一張圖放大、模糊之後補滿。 */
function paint(cv, img, shape) {
  const [w, h] = SIZE[shape], c = cv.getContext('2d', { willReadFrequently: true }), tiny = el('canvas');
  const put = (to, k, tw, th) => to.drawImage(img, (tw - img.width * k) / 2, (th - img.height * k) / 2, img.width * k, img.height * k);
  Object.assign(cv, { width: w, height: h });
  Object.assign(tiny, { width: w / 40, height: h / 40 });
  const t = tiny.getContext('2d');
  t.imageSmoothingQuality = c.imageSmoothingQuality = 'high';
  put(t, Math.max(tiny.width / img.width, tiny.height / img.height), tiny.width, tiny.height);      // 縮到很小再放大，就模糊了。Safari 沒有 filter
  c.fillStyle = '#080a0e';                             // 透明的圖，底下是深色
  c.fillRect(0, 0, w, h);
  c.globalAlpha = .45;
  c.drawImage(tiny, 0, 0, w, h);
  c.globalAlpha = 1;
  put(c, Math.min(w / img.width, h / img.height), w, h);
}

/** 畫布 → 影片用的畫素（yuv420p，BT.709）。伺服器會先壓成影片，所以格式要跟它講好的一樣。 */
function convert({ data: px, width: w, height: h }) {
  const out = new Uint8ClampedArray(w * h * 1.5);
  let u = w * h, v = u * 1.25;
  for (let y = 0; y < h; y += 2) {
    for (let x = 0; x < w; x += 2) {
      let r = 0, g = 0, b = 0;
      for (let k = 0; k < 4; k++) {                    // 顏色四格共用一個，亮度一格一個
        const at = (y + (k >> 1)) * w + x + (k & 1), R = px[at * 4], G = px[at * 4 + 1], B = px[at * 4 + 2];
        out[at] = 16 + .18259 * R + .61423 * G + .06201 * B;
        r += R; g += G; b += B;
      }
      out[u++] = 128 + (-.10064 * r - .33857 * g + .43922 * b) / 4;
      out[v++] = 128 + (.43922 * r - .39894 * g - .04027 * b) / 4;
    }
  }
  return out;
}

async function pack(cv) {
  const blob = new Blob([convert(cv.getContext('2d').getImageData(0, 0, cv.width, cv.height))]);
  return window.CompressionStream ? new Response(blob.stream().pipeThrough(new CompressionStream('gzip'))).blob() : blob;      // 舊的 iPhone 不會壓，就直接送
}

/** 用 <img> 打開：手機直著拍的照片會自己轉正，舊的瀏覽器也一樣。 */
async function open(file) {
  const src = URL.createObjectURL(file), img = Object.assign(el('img'), { src });
  try {
    await img.decode();
    if (img.width && img.height) return img;
  } catch { /* 不是圖片，或這個瀏覽器不認得的格式 */ } finally { URL.revokeObjectURL(src); }
  throw new Problem('badpicture');
}

/** 選好檔案之後：先看觀眾會看到的樣子，再決定要不要用。done：換好之後要做什麼；等的時候就算關掉對話框，也會做。 */
async function preview(file, done) {
  const img = await open(file), cv = el('canvas', 'card'), wait = el('p', 'note', T.cardFit);
  let shape = img.width >= img.height ? 'landscape' : 'portrait';
  const show = v => { shape = v; paint(cv, img, shape); };
  show(shape);
  await dialog(T.cardLook, [cv, radios(T.cardShape, T.cardOpt, shape, show), wait], [[T.cardUse, async () => {
    wait.textContent = T.cardWait;
    try {
      await call(`/api/me/card?shape=${shape}`, await pack(cv));
      await done();
    } finally {
      wait.textContent = T.cardFit;
    }
    return true;
  }, 'main'], [T.cancel, false]]);
}

/** 設定頁的那一欄。busy：正在直播，不能換。 */
export function card(busy, save) {
  const box = el('div'), pick = el('input');
  Object.assign(pick, { type: 'file', accept: 'image/png,image/jpeg,image/webp', hidden: true });
  const button = (text, work) => Object.assign(btn('small', text, work), { disabled: busy });
  const draw = () => {
    const { own } = me, img = own && Object.assign(el('img', 'card'), { src: `/api/me/card?${own.name}`, alt: T.card });
    if (own) [img.width, img.height] = SIZE[own.shape];
    box.replaceChildren(...[own ? el('div', 'f', T.card) : choose(T.card, T.cardOpt, me.card, v => save({ card: v }), busy), el('p', 'note', me.mode === 'via' ? T.cardVia : T.cardNote), img, pick,
      button(own ? T.cardChange : T.cardOwn, () => pick.click()), own && button(T.cardBack, async () => { await save({ card: me.card }); draw(); })].filter(Boolean));
  };
  pick.onchange = async () => {
    const [file] = pick.files;
    try {
      if (file) await preview(file, async () => { await load(); draw(); toast(T.saved); });
    } catch (e) { complain(e); } finally { pick.value = ''; }             // 清掉，再選同一張才會有反應
  };
  draw();
  return box;
}

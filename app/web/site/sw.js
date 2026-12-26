// 只給 OBS 用，由 link.js 裝上。電腦開機時，OBS 常常比網路早開；它的瀏覽器來源載入失敗就停在空白，要有人在電腦前面按重新整理。
// 所以在電腦裡存一份控制頁和浮層：連得到就拿新的，連不到就用存的。頁面打開之後，自己會一直重連。
const PAGES = ['/agent', '/o'], PARTS = ['agent.js', 'o.js', 'o.css', 'link.js', 'words.js', 'fit.js', 'dom.js', 'tick.js', 'icon.svg'];
let fresh = null;

async function get(path, cache) {
  const r = await fetch(path, { cache, signal: AbortSignal.timeout(5000) });
  if (!r.ok) throw new Error(path);                  // 中繼站在重開，或 Cloudflare 說連不到
  return r;
}

/**
 * 整組一起換，新舊才不會混在一起。這一版的檔案在哪個資料夾，頁面裡有寫。
 * OBS 會同時打開好幾頁，10 秒內只拿一次。重新載入的要再拿：多半是中繼站更新了，頁面自己要換成新的（dom.js 的 renew）。
 */
function renew(again) {
  if (again) fresh = null;
  return fresh ||= (async () => {
    try {
      const pages = await Promise.all(PAGES.map(p => get(p, 'no-cache'))), [base, other] = await Promise.all(pages.map(async r => (await r.clone().text()).match(/\/s\/\w+\//)[0]));
      if (base !== other) return;                    // 剛好在更新，兩頁不是同一版
      const parts = PARTS.map(f => base + f), all = [...PAGES, ...parts], got = [...pages, ...await Promise.all(parts.map(p => get(p)))], box = await caches.open('obs');
      await Promise.all(got.map((r, i) => box.put(all[i], r)));
      for (const old of await box.keys()) if (!all.includes(new URL(old.url).pathname)) await box.delete(old);
    } catch { /* 連不到 */ } finally { setTimeout(() => { fresh = null; }, 10_000); }
  })();
}

addEventListener('install', e => e.waitUntil(renew().then(() => skipWaiting())));
addEventListener('activate', e => e.waitUntil(clients.claim()));
addEventListener('fetch', e => {
  const { origin, pathname } = new URL(e.request.url);
  if (e.request.method !== 'GET' || origin !== location.origin || !(PAGES.includes(pathname) || PARTS.includes(pathname.split('/').pop()))) return;
  e.respondWith((async () => {
    if (e.request.mode === 'navigate') await renew(e.request.isReloadNavigation);
    return await caches.match(pathname) || fetch(e.request);
  })());
});

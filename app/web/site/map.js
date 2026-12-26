// 浮層的地圖：自己的位置固定在正中間，地圖在底下移動，走過的路畫成亮線。
// 圖資是自己放的 PMTiles，不連別人的圖資伺服器。沒有圖資的地區只畫走過的路線。
import { api, el } from './dom.js';

const ZOOMS = [[0, 16.6], [6, 16.4], [15, 15.9], [30, 15.2], [60, 14.5], [100, 13.9], [160, 13.4]];              // [時速, 縮放]。越快看得越遠
const smooth = 'obsstudio' in window;                // 手機上不做滑動的動畫，省電
let gl, areas = [];                                  // maplibre-gl；中繼站有的圖資：[檔名, 西, 南, 東, 北]

const load = (tag, set) => new Promise((ok, no) => { document.head.append(Object.assign(document.createElement(tag), set, { onload: ok, onerror: no })); });
const areaOf = d => (areas.find(([, w, s, e, n]) => d.lon >= w && d.lat >= s && d.lon <= e && d.lat <= n) || [''])[0];
const here = file => new URL(`./map/${file}`, import.meta.url).href;
const address = file => `${location.origin}/tiles/${file}`;
const lines = d => ({ type: 'Feature', properties: {}, geometry: { type: 'MultiLineString', coordinates: d.track } });

function zoomFor(kmh) {
  const v = Math.max(0, kmh || 0), i = ZOOMS.findIndex(([k]) => v <= k);
  if (i < 1) return ZOOMS[i < 0 ? ZOOMS.length - 1 : 0][1];
  const [a, za] = ZOOMS[i - 1], [b, zb] = ZOOMS[i];
  return za + (zb - za) * (v - a) / (b - a);
}

function draw(box, base, d) {
  const style = structuredClone(base), area = areaOf(d), track = (id, paint) => ({ id, type: 'line', source: 'track', layout: { 'line-cap': 'round', 'line-join': 'round' }, paint });
  if (area) style.sources.protomaps.url = `pmtiles://${address(area)}`;
  else {
    delete style.sources.protomaps;
    style.layers = style.layers.filter(l => l.source !== 'protomaps');
  }
  style.sources.track = { type: 'geojson', data: lines(d) };
  style.layers.push(track('track_glow', { 'line-color': '#00f0ff', 'line-width': 11, 'line-blur': 7, 'line-opacity': .38 }), track('track_line', { 'line-color': '#7ff8ff', 'line-width': 3 }));
  const map = new gl.Map({ container: box, style, center: [d.lon, d.lat], zoom: zoomFor(d.kmh), interactive: false, attributionControl: false, fadeDuration: 0, renderWorldCopies: false });
  map.on('error', e => console.warn(e.error));       // 圖資拿不到時，照樣畫路線
  return { map, area };
}

/** n：第幾次試。 */
export async function open(box, code, n) {
  const key = { 'X-Code': code };                    // 拿圖資要帶浮層碼，不然誰都能拿來灌流量
  let style;
  [gl, style, areas] = await Promise.all([import(`./map/maplibre-gl.mjs?${n}`), api(here('style.json')), api(address(''), undefined, key), load('script', { src: here('pmtiles.js') }), load('link', { rel: 'stylesheet', href: here('maplibre-gl.css') })]);
  const protocol = new pmtiles.Protocol();           // pmtiles.js 建立的全域物件
  for (const [file] of areas) protocol.add(new pmtiles.PMTiles(new pmtiles.FetchSource(address(file), new Headers(key))));
  gl.setWorkerUrl(here('maplibre-gl-worker.mjs'));
  gl.addProtocol('pmtiles', protocol.tile);

  const frame = el('div', 'maplibregl-map'), me = el('i', 'me');                      // 先有這個 class 才有大小：地圖一建立就會去量
  let on = null, zoom = 0, last = null;
  box.append(frame, me, el('small', '', '© OpenStreetMap'));

  /** 量到的大小不對（建立時還沒排好版的話，它會用 400×300），就再量一次。 */
  function fit(canvas) {
    if (frame.clientWidth && (canvas.clientWidth !== frame.clientWidth || canvas.clientHeight !== frame.clientHeight)) on.map.resize();
  }

  function show(d, again) {
    const same = d === last && !again;
    last = d;
    if (on && on.area !== areaOf(d)) {               // 到了另一個有圖資的地區
      on.map.remove();
      on = null;
    }
    me.classList.toggle('to', d.to != null);
    me.style.transform = d.to == null ? '' : `rotate(${d.to}deg)`;
    if (!on) {
      on = draw(frame, style, d);
      zoom = zoomFor(d.kmh);
      on.map.once('load', () => show(last, true));   // 載入的時候又走了幾步
      return;
    }
    fit(on.map.getCanvas());
    const want = zoomFor(d.kmh), track = on.map.getSource('track'), far = Math.abs(want - zoom) > .15;
    if (same && !far) return;                        // 沒有新的位置就不重畫，省電
    if (far) zoom += (want - zoom) / 2;              // 紅燈一停不會馬上拉到最近
    if (track) track.setData(lines(d));
    on.map[smooth ? 'easeTo' : 'jumpTo']({ center: [d.lon, d.lat], zoom, duration: 1500, easing: x => x });
  }
  return { show };
}

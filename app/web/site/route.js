// 一站一站的路線圖。直播頁、懶人包和首頁都用這一個。
import { el } from './dom.js';

/**
 * list：每一站 {name, val, s}；legs：每兩站之間的線。
 * 站和線的狀態一樣：ok 正常；weak 不穩，或沒有回應；down 應該要通，但是斷了；off 還沒接上。懶人包只是說明會經過哪裡，用 way。
 */
export function stops(list, legs) {
  return list.map(({ name, val, s }, i) => {
    const li = el('li', '', el('b', '', name), el('span', 'n', val));
    li.dataset.s = s;
    if (legs[i]) {
      const leg = el('span', 'leg');
      leg.dataset.s = legs[i];
      li.append(leg);
    }
    return li;
  });
}

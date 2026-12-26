// 直播畫面上的資訊怎麼排。浮層和「功能」頁的預覽用同一份，看到的才會一樣。
import { el } from './dom.js';

/** 折行時，數字和單位不能拆開，所以一段一段包起來。溫度、日期後面，還有中間空一格的地方可以折；城市的名稱很長，也可以折。 */
export const pieces = text => text.split(/(-?\d+°[CF])( )|(.*?）)|(　)/).filter(Boolean).map(x => /\s$/.test(x) ? x : el('span', 'w', x));

/** 裡面的字超出框了（兩邊的留白不算）。差不到 1 像素的看不出來。 */
function cut(e) {
  const text = document.createRange(), css = getComputedStyle(e);
  text.selectNodeContents(e);
  return text.getBoundingClientRect().width > e.getBoundingClientRect().width - parseFloat(css.paddingLeft) - parseFloat(css.paddingRight) + 1;
}

/**
 * 放不下時，先讓比較長的折行（左右各佔一半，就不會撞在一起），還是不行就全部一起縮小。不會疊在一起，不會超出畫面，也不會被切掉。
 * box 是整個畫面，corners 是放在上面的幾個位置（tl、tr、bl、br、bc）。
 * 回傳用到第幾級：0 是原本的樣子，1 是折行，之後每一級小一成，最小一半。from 是從第幾級開始試。
 */
export function arrange(box, corners, from = 0) {
  const things = Object.values(corners).flatMap(c => [...c.children]).filter(e => !e.classList.contains('off'));
  const tight = () => {
    const edge = box.getBoundingClientRect(), gap = edge.width * .006;
    const out = r => r.left < edge.left - 1 || r.right > edge.right + 1 || r.top < edge.top - 1 || r.bottom > edge.bottom + 1;
    const all = things.map(e => [e.getBoundingClientRect(), e]).filter(([r]) => r.width);
    return all.some(([r, e], i) => out(r) || (!e.classList.contains('map') && cut(e))
      || all.slice(i + 1).some(([s]) => r.left < s.right + gap && s.left < r.right + gap && r.top < s.bottom && s.top < r.bottom));
  };
  for (let n = from; ; n++) {
    box.toggleAttribute('data-fold', n > 0);
    box.style.setProperty('--fit', n > 1 ? (11 - n) / 10 : 1);
    settle(corners, box.clientWidth);
    if (n >= 6 || !tight()) return n;
  }
}

/** 字幕在正下方，不能跟兩個角落的東西疊在一起。旁邊有地圖就變窄；太窄的話（直的畫面）改成往上移。 */
function settle({ bl, br, bc }, w) {
  if (!bc) return;
  const low = [bl, br].filter(Boolean), map = low.map(c => c.querySelector('.map:not([hidden])')).find(Boolean);
  const side = map ? map.offsetWidth + .048 * w : 0, beside = side > 0 && w - 2 * side > .45 * w;
  const tall = Math.max(0, ...low.filter(c => !(beside && c.contains(map))).map(c => c.offsetHeight));
  bc.style.left = bc.style.right = beside ? `${side}px` : '';
  bc.style.bottom = tall ? `${tall + .038 * w}px` : '';
}

// QR code：只做這裡用得到的，位元組模式、容錯等級 L、版本 1 到 40（最多 2,953 個字）。
// 自己做，是因為要編的內容裡有推流碼，不能交給外面的服務或套件。
const ECC = [7, 10, 15, 20, 26, 18, 20, 24, 30, 18, 20, 24, 26, 30, 22, 24, 28, 30, 28, 28, 28, 28, 30, 30, 26, 28, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30];
const BLOCKS = [1, 1, 1, 1, 1, 2, 2, 2, 2, 4, 4, 4, 4, 4, 6, 6, 6, 6, 7, 8, 8, 9, 9, 10, 12, 12, 12, 13, 14, 15, 16, 17, 18, 19, 19, 20, 21, 22, 24, 25];
const MASKS = [
  (x, y) => (x + y) % 2, (x, y) => y % 2, x => x % 3, (x, y) => (x + y) % 3, (x, y) => (Math.floor(x / 3) + Math.floor(y / 2)) % 2,
  (x, y) => x * y % 2 + x * y % 3, (x, y) => (x * y % 2 + x * y % 3) % 2, (x, y) => ((x + y) % 2 + x * y % 3) % 2];

const aligns = v => (v === 1 ? 0 : Math.floor(v / 7) + 2);

/** 這個版本總共放得下幾個位元組（含容錯）。 */
function room(v) {
  const n = aligns(v);
  return Math.floor(((16 * v + 128) * v + 64 - (n ? (25 * n - 10) * n - 55 : 0) - (v >= 7 ? 36 : 0)) / 8);
}

function times(a, b) {                              // GF(2^8) 的乘法
  let z = 0;
  for (let i = 7; i >= 0; i--) z = (z << 1) ^ ((z >>> 7) * 0x11d) ^ ((b >>> i & 1) * a);
  return z;
}

function divisor(n) {
  const out = new Array(n - 1).fill(0).concat(1);
  for (let i = 0, root = 1; i < n; i++, root = times(root, 2)) {
    for (let j = 0; j < n; j++) out[j] = times(out[j], root) ^ (out[j + 1] || 0);
  }
  return out;
}

function remainder(data, by) {
  const out = by.map(() => 0);
  for (const b of data) {
    const f = b ^ out.shift();
    out.push(0);
    by.forEach((c, i) => { out[i] ^= times(c, f); });
  }
  return out;
}

/** 內容 → 分段、加容錯、交錯排好的位元組。 */
function codewords(bytes, v) {
  const total = room(v), blocks = BLOCKS[v - 1], ecc = ECC[v - 1], size = total - ecc * blocks, bits = [];
  const put = (value, n) => { for (let i = n - 1; i >= 0; i--) bits.push(value >>> i & 1); };
  put(4, 4);
  put(bytes.length, v < 10 ? 8 : 16);
  bytes.forEach(b => put(b, 8));
  put(0, Math.min(4, size * 8 - bits.length));
  while (bits.length % 8) bits.push(0);
  const data = [];
  for (let i = 0; i < bits.length; i += 8) data.push(parseInt(bits.slice(i, i + 8).join(''), 2));
  for (let pad = 0xec; data.length < size; pad ^= 0xec ^ 0x11) data.push(pad);

  const short = blocks - total % blocks, len = Math.floor(total / blocks) - ecc, by = divisor(ecc), parts = [];
  for (let i = 0, k = 0; i < blocks; i++) {
    const part = data.slice(k, k += len + (i < short ? 0 : 1));
    parts.push([part, remainder(part, by)]);
  }
  const out = [];
  for (let i = 0; i <= len; i++) for (const [part] of parts) if (i < part.length) out.push(part[i]);
  for (let i = 0; i < ecc; i++) for (const [, check] of parts) out.push(check[i]);
  return out;
}

/** 分數越低越好掃：長條、方塊、像定位點的圖案、黑白不平均都要扣分。 */
function penalty(m) {
  const n = m.length;
  let bad = 0, dark = 0;
  const line = get => {
    let run = 0, last = -1, history = 0;
    for (let i = 0; i < n; i++) {
      const c = get(i);
      run = c === last ? run + 1 : 1;
      last = c;
      bad += run === 5 ? 3 : run > 5 ? 1 : 0;
      history = (history << 1 | c) & 0x7ff;
      if (i >= 10 && (history === 0x5d || history === 0x5d0)) bad += 40;
    }
  };
  for (let y = 0; y < n; y++) {
    line(x => m[y][x]);
    line(x => m[x][y]);
    for (let x = 0; x < n; x++) {
      dark += m[y][x];
      if (x && y && m[y][x] === m[y - 1][x] && m[y][x] === m[y][x - 1] && m[y][x] === m[y - 1][x - 1]) bad += 3;
    }
  }
  return bad + Math.floor(Math.abs(dark / n / n - .5) * 20) * 10;
}

/** 回傳 {size, path}：邊長幾格、黑色格子的 SVG 路徑。放不下就回傳 null。 */
export function qr(text) {
  const bytes = [...new TextEncoder().encode(text)];
  let v = 1;
  while (v <= 40 && room(v) - ECC[v - 1] * BLOCKS[v - 1] < bytes.length + (v < 10 ? 2 : 3)) v++;
  if (v > 40) return null;
  const size = v * 4 + 17, m = Array.from({ length: size }, () => new Array(size).fill(0)), fixed = m.map(r => r.slice());
  const set = (x, y, on) => { if (x >= 0 && y >= 0 && x < size && y < size) { m[y][x] = Number(on); fixed[y][x] = 1; } };
  const square = (cx, cy, r, light) => { for (let y = -r; y <= r; y++) for (let x = -r; x <= r; x++) set(cx + x, cy + y, !light.includes(Math.max(Math.abs(x), Math.abs(y)))); };

  for (let i = 0; i < size; i++) { set(6, i, i % 2 === 0); set(i, 6, i % 2 === 0); }
  for (const [x, y] of [[3, 3], [size - 4, 3], [3, size - 4]]) square(x, y, 4, [2, 4]);
  const n = aligns(v), step = n > 1 ? Math.floor((v * 8 + n * 3 + 5) / (n * 4 - 4)) * 2 : 0;
  const at = Array.from({ length: n }, (_, i) => (i ? size - 7 - (n - 1 - i) * step : 6));
  at.forEach((x, i) => at.forEach((y, j) => {
    if (!(i === 0 && j === 0) && !(i === 0 && j === n - 1) && !(i === n - 1 && j === 0)) square(x, y, 2, [1]);
  }));
  const format = mask => {                          // 容錯等級和遮罩的編號，寫兩份
    let r = 8 | mask;
    for (let i = 0; i < 10; i++) r = r << 1 ^ (r >>> 9) * 0x537;
    const bits = ((8 | mask) << 10 | r) ^ 0x5412, bit = i => bits >>> i & 1;
    for (let i = 0; i < 6; i++) set(8, i, bit(i));
    set(8, 7, bit(6)); set(8, 8, bit(7)); set(7, 8, bit(8));
    for (let i = 9; i < 15; i++) set(14 - i, 8, bit(i));
    for (let i = 0; i < 8; i++) set(size - 1 - i, 8, bit(i));
    for (let i = 8; i < 15; i++) set(8, size - 15 + i, bit(i));
    set(8, size - 8, 1);
  };
  format(0);
  if (v >= 7) {
    let r = v;
    for (let i = 0; i < 12; i++) r = r << 1 ^ (r >>> 11) * 0x1f25;
    for (let i = 0; i < 18; i++) {
      const on = (v << 12 | r) >>> i & 1, a = size - 11 + i % 3, b = Math.floor(i / 3);
      set(a, b, on);
      set(b, a, on);
    }
  }

  const data = codewords(bytes, v);                 // 從右下角開始，兩格兩格上下來回
  for (let right = size - 1, i = 0; right > 0; right -= 2) {
    if (right === 6) right = 5;
    for (let k = 0; k < size; k++) {
      for (const x of [right, right - 1]) {
        const y = (right + 1 & 2) === 0 ? size - 1 - k : k;
        if (!fixed[y][x] && i < data.length * 8) { m[y][x] = data[i >>> 3] >>> 7 - (i & 7) & 1; i++; }
      }
    }
  }
  const flip = mask => { for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) if (!fixed[y][x] && MASKS[mask](x, y) === 0) m[y][x] ^= 1; };
  let best = 0, least = Infinity;
  for (let mask = 0; mask < 8; mask++) {
    flip(mask);
    format(mask);
    const p = penalty(m);
    if (p < least) [best, least] = [mask, p];
    flip(mask);
  }
  flip(best);
  format(best);

  let path = '';
  m.forEach((row, y) => {
    for (let x = 0; x < size; x++) {
      if (!row[x]) continue;
      let w = 1;
      while (row[x + w]) w++;
      path += `M${x} ${y}h${w}v1h-${w}z`;
      x += w;
    }
  });
  return { size, path };
}

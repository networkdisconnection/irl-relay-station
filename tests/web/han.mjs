// 繁體用 Big5 收的字，簡體用 GB2312 收的字。混到另一種就會被抓出來。check.mjs 查文字檔，browser.mjs 查真的畫面。
const range = (a, b) => Array.from({ length: b - a + 1 }, (_, i) => a + i);

function chars(encoding, rows, cells) {
  const d = new TextDecoder(encoding), out = new Set();
  for (const a of rows) for (const b of cells) for (const c of d.decode(new Uint8Array([a, b]))) if (/\p{Script=Han}/u.test(c)) out.add(c);
  return out;
}

const KNOWN = { tw: chars('big5', range(0xa4, 0xf9), [...range(0x40, 0x7e), ...range(0xa1, 0xfe)]), cn: chars('gbk', range(0xb0, 0xf7), range(0xa1, 0xfe)) };

/** 這段文字裡，不屬於這種語言的字。 */
export const odd = (lang, text) => [...new Set(text.match(/\p{Script=Han}/gu))].filter(c => !KNOWN[lang].has(c)).join('');

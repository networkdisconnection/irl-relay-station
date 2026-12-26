// 登入的人是誰，和打 API 的共同規矩：帶 CSRF 權杖、要再輸入密碼時就問、被登出時回到登入頁。
import { api, dialog, el, Problem, say } from './dom.js';
import { fill, T } from './text.js';

export let me = null;
let out = () => {};
/** 還不能直播的人沒有這些設定，頁面就照只用手機的樣子顯示。 */
const PLAIN = { mode: 'relay', auto: true, tried: true, offair: 10, card: 'landscape', own: null, target: null, region: 'out', settings: { lang: '', china: false, twitch: '', orders: false } };

/** 被登出時要做什麼。 */
export const whenOut = fn => { out = fn; };

export async function load() {
  me = { ...PLAIN, ...await api('/api/me') };
  return me;
}

say.words = e => {
  if (!(e instanceof Problem)) return T.err.server;
  return e.code ? fill(T.err[e.code] || T.err.server, e.more) : '';
};

const stopped = () => new Problem('');               // 使用者自己取消，或已經換頁：不用再說什麼

export async function call(path, data) {
  for (let turn = 0; ; turn++) {
    try {
      return await api(path, data, { 'X-CSRF': me ? me.csrf : '' });
    } catch (e) {
      if (e.code === 'login' && e.status === 401) {
        me = null;
        out();
        throw stopped();
      } else if (e.code === 'again') {
        if (!await password()) throw stopped();
      } else if (e.code === 'csrf' && !turn) {        // 在別的分頁重新登入過
        await load();
      } else throw e;
    }
  }
}

/** 敏感的動作要再輸入一次密碼。 */
async function password() {
  const input = secret('current-password'), label = el('label', 'f', T.pass, input);
  const answer = dialog(T.again, [el('p', 'note', T.againNote), label], [[T.ok, async () => {
    try {
      await api('/api/me/again', { password: input.value }, { 'X-CSRF': me.csrf });
    } catch (e) {
      input.select();
      throw e.code === 'wrong' ? new Problem('wrongpass', e.status) : e;
    }
    return true;
  }, 'main'], [T.cancel, false]]);
  input.onkeydown = e => { if (e.key === 'Enter') input.closest('dialog').querySelector('.btn.main').click(); };
  return answer;
}

export function secret(kind) {
  const input = el('input');
  input.type = 'password';
  input.autocomplete = kind;
  return input;
}

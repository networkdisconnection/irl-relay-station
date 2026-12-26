// 進門：首頁的說明和登入、註冊、忘記密碼、接受邀請，和手機登入碼進來的人補輸入密碼。
import { api, btn, busy, complain, dialog, el, glide, Problem, say, toast } from './dom.js';
import { stops } from './route.js';
import { call, me, secret } from './session.js';
import { fill, lang, T } from './text.js';

/** 一欄：標題、輸入框、說明。 */
export function field(label, input, note) {
  return [el('label', 'f', label, input), note ? el('p', 'note', note) : null];
}

function name(value = '') {
  const i = el('input');
  Object.assign(i, { type: 'text', autocomplete: 'username', autocapitalize: 'none', spellcheck: false, value, required: true });
  return i;
}

const mailbox = (value = '') => Object.assign(el('input'), { type: 'email', autocomplete: 'email', maxLength: 254, value, required: true });
/** 信裡的驗證碼。手機會跳出數字鍵盤，有些還會自己從信裡帶進來。 */
const digits = () => Object.assign(el('input', 'n'), { type: 'text', inputMode: 'numeric', autocomplete: 'one-time-code', required: true });

/** 要設新的密碼的那一欄。 */
const fresh = () => Object.assign(secret('new-password'), { required: true, minLength: 12, maxLength: 128 });

function reveal(input) {
  const box = el('input');
  box.type = 'checkbox';
  box.onchange = () => { input.type = box.checked ? 'text' : 'password'; };
  return el('label', 'tick', box, T.show);
}

/** 表單。work 出錯時，把原因寫在按鈕上面。 */
export function form(title, inside, submit, work) {
  const wrong = el('p', 'wrong'), b = btn('main', submit), f = el('form', 'enter', el('h2', '', title), ...inside.flat(), wrong, b);
  wrong.setAttribute('role', 'alert');
  b.type = 'submit';
  f.onsubmit = e => {
    e.preventDefault();
    wrong.textContent = '';
    busy(b, async () => {
      try { await work(); } catch (x) {
        if (!(x instanceof Problem)) throw x;
        wrong.textContent = say.words(x);
      }
    });
  };
  return f;
}

const PATIENCE = 8000;
let loaded = null;

/** Cloudflare 的程式，只能從它那裡載入。整頁只載一次，沒載到的話，下次再試。 */
const turnstile = () => (loaded ||= new Promise((ok, no) => {
  const s = el('script');
  s.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';
  s.onload = () => ok(window.turnstile);
  s.onerror = no;
  document.head.append(s);
}).catch(e => { loaded = null; throw e; }));

/** 還沒登入時，中繼站會說的：human 要不要放 Cloudflare 的驗證，open 能不能自己註冊，mail 能不能用 Email 重設密碼，contact 怎麼聯絡管理員。 */
const door = () => api('/api/me').then(() => ({}), e => { if (e.status === 401) return e.more; throw e; });

/** 先問中繼站，再照它說的畫。 */
function asked(root, draw) {
  let stop = null;
  door().then(told => { stop = draw(told); }).catch(e => root.append(el('div', 'enter', el('p', '', say.words(e)), btn('main', T.retry, () => location.reload()))));
  return () => stop && stop();
}

/**
 * Cloudflare 的驗證：確認來的是人，不是程式。中繼站有設定才會出現。action：在哪一頁，跟後端（turnstile.py）說好的。
 * 在有些地方或開著 VPN 時，可能載不到，也可能一直過不了，所以最多等 8 秒。還是沒有結果就照樣送出，由中繼站決定讓不讓進。
 */
function human(action, told) {
  const box = el('div', 'human');
  let ts, id, token = '', wake = () => {}, hopeless = false;
  box.hidden = true;
  (async () => {
    const { human: sitekey } = await told;
    if (!sitekey) throw new Error('沒有驗證');
    box.hidden = false;                              // 先把位置留好，不然等一下按鈕會跳開
    ts = await turnstile();
    if (!box.isConnected) return;                    // 載入的時候已經換頁了
    id = ts.render(box, {
      sitekey, action, size: box.clientWidth < 300 ? 'compact' : 'flexible', language: T.lang === 'zh-Hans' ? 'zh-cn' : 'zh-tw', 'response-field': false,
      callback: x => { token = x; wake(); }, 'expired-callback': () => { token = ''; }, 'error-callback': () => true });      // 出錯時它會自己再試
  })().catch(() => {
    box.hidden = hopeless = true;
    wake();
  });
  return {
    box,
    /** 一個只能用一次。還在驗證的話，等它一下。 */
    async token() {
      if (!token && !hopeless) await new Promise(ok => { wake = ok; setTimeout(ok, PATIENCE); });
      const x = token;
      token = '';
      return x;
    },
    again() { if (id) ts.reset(id); },
    close() { if (id) ts.remove(id); } };
}

/** 怎麼聯絡管理員。Email 可以直接按；自己一行，不然會斷在奇怪的地方。 */
export const reach = (text, contact) => el('p', 'note reach', text, el('br'), /^[^\s@]+@[^\s@]+$/.test(contact) ? Object.assign(el('a', '', contact), { href: `mailto:${contact}` }) : contact);
const to = (cls, text, href) => Object.assign(el('a', `btn ${cls}`.trim(), text), { href });
/** 主要按鈕下面的小字：換一條路走。to 是網址，或按了要做的事。 */
const aside = (text, to) => Object.assign(el(typeof to === 'string' ? 'a' : 'button', 'quiet', text), typeof to === 'string' ? { href: to } : { type: 'button', onclick: to });

/** 登入的表單就在同一頁：捲過去、框起來亮一下、把游標放好。 */
function lead(card, input) {
  glide(card);
  input.focus({ preventScroll: true });
  card.classList.remove('here');
  card.getBoundingClientRect();                      // 重新排版過，再按一次才會再亮一次
  card.classList.add('here');
}

/** 首頁的說明：這裡在做什麼、手機斷線時會怎麼樣、怎麼開始用。已經有帳號的人，按一下就帶到登入的表單。 */
function intro(told, toLogin) {
  const { front: F, val: V, stop3: S } = T, go = el('div', 'go');
  const scene = (title, ...of) => el('figure', '', el('figcaption', '', title), el('ol', 'route', ...stops([S.phone, S.relay, S.twitch].map((name, i) => ({ name, val: of[i][0], s: of[i][1] })), [of[0][1], of[2][1]])));
  const how = el('div', '', el('h3', '', F.how), el('ol', 'how', ...F.steps.map(([title, text]) => el('li', '', el('strong', '', title), el('span', 'note', text)))));
  how.hidden = true;                                 // 從註冊開始的步驟，沒有開放註冊時照著做也沒有用
  told.then(({ open, contact, lost }) => {
    how.hidden = !open;
    go.append(open ? to('main', T.signUp, '/join') : lost ? '' : el('div', 'shut', el('strong', '', T.closed[0]), contact ? reach(T.closed[2], contact) : ''), el('p', 'have', T.haveOne, aside(T.login, toLogin)));
  });
  return el('section', 'intro', el('h2', '', F.title), el('p', '', F.text), el('p', '', F.more), go,
    el('div', 'scenes', scene(F.good, ['5.2 Mbps', 'ok'], [V.line, 'ok'], [F.seen, 'ok']), scene(F.lost, [V.none, 'down'], [V.again, 'ok'], [V.card, 'ok'])), how);
}

export function login(root, done) {
  const told = door().catch(() => ({ lost: true })), user = name(), pass = secret('current-password'), check = human('login', told), side = el('div', 'door');
  pass.required = true;
  const main = form(T.login, [field(T.userOr, user), field(T.pass, pass), reveal(pass), check.box], T.login, async () => {
    try {
      await api('/api/login', { login: user.value.trim(), password: pass.value, human: await check.token() });
    } catch (e) {
      check.again();
      throw e;
    }
    await done();
  });
  root.className = 'front';
  side.append(main);
  root.append(intro(told, () => lead(main, user)), side);
  told.then(({ mail, contact }) => {
    if (mail) main.append(aside(T.forgot, '/forgot'));
    if (contact || !mail) side.append(el('div', 'enter', contact ? reach(mail ? T.report[1] : T.loginAsk, contact) : el('p', 'note', T.loginNote)));
  });
  return check.close;
}

const HOLD = 15 * 60e3;                              // 驗證碼多久會過期，跟後端（mail.py）一樣

/** 記住驗證碼寄到哪裡了：手機切到信箱 App 再回來時，這一頁常常會重新載入，要接得下去。 */
function sent(now) {
  try {
    if (now) sessionStorage.setItem('sent', JSON.stringify(now));
    else if (now === null) sessionStorage.removeItem('sent');
    return JSON.parse(sessionStorage.getItem('sent')) || {};
  } catch { return {}; }                             // 不給存的瀏覽器
}

/**
 * 用 Email 確認是本人，分成兩步：先寄驗證碼，再輸入驗證碼和其他要填的（inside，送出的內容是 data()）。兩步一直都在頁面上，只顯示一個，回到上一步時，填過的都還在。
 * kind 是 join 或 forgot：後端的路徑，也是 Cloudflare 驗證的動作。Email 有沒有帳號，網頁上不會說，寫在信裡。
 */
function byMail(root, told, kind, { title, note, more = [], inside, submit, data, after }) {
  const last = sent(), going = last.page === kind && Date.now() - last.at < HOLD, email = mailbox(last.email), code = digits(), where = el('p', 'note reach'), place = el('div'), have = aside(T.haveCode, () => { show(true); code.focus(); });
  let check = null, box = going ? last.email : '';
  const first = form(title, [el('p', 'note', note), field(T.email, email, T.emailNote), ...more, place], T.sendCode, async () => {
    const address = email.value.trim();
    try {
      await api(`/api/${kind}/code`, { email: address, human: await check.token(), lang: lang() });
    } catch (e) {
      check.again();
      throw e;
    }
    box = address;
    code.value = '';
    sent({ page: kind, email: address, at: Date.now() });
    show(true);
    code.focus();
  });
  const second = form(title, [where, field(T.code, code, T.codeNote), ...inside], submit, async () => {
    await api(`/api/${kind}`, { email: box, code: code.value, ...data() });
    sent(null);
    location.replace('/');
  });
  function show(next) {
    first.hidden = next;
    second.hidden = !next;
    have.hidden = !box;
    where.textContent = fill(T.sentTo, { email: box });
    if (next) return;
    if (check) return check.again();                 // 一個只能用一次
    check = human(kind, told);
    place.append(check.box);
  }
  first.append(have);
  second.append(aside(T.sendAgain, () => { show(false); email.focus(); }));
  root.append(first, second, el('div', 'enter', ...after));
  show(going);
  return () => check && check.close();
}

/** 自己註冊。沒有開放的話，說明要怎麼辦。 */
export const signUp = root => asked(root, told => {
  const { open, contact } = told, user = name(), pass = fresh();
  if (!open) return root.append(el('div', 'enter', el('h2', '', T.closed[0]), el('p', 'note', T.closed[1]), contact && reach(T.closed[2], contact), to('main', T.toLogin, '/')));
  return byMail(root, told, 'join', {
    title: T.signUp, note: T.signUpNote, more: [el('details', '', el('summary', '', T.kept), kept())], submit: T.signUpDo,
    inside: [field(T.user, user, T.newUserNote), field(T.pass, pass, T.newPassNote), reveal(pass)], data: () => ({ login: user.value.trim(), password: pass.value }),
    after: [el('p', 'note', T.haveOne), to('', T.toLogin, '/')] });
});

/** 忘記密碼。還不能寄信，或是帳號沒有設定 Email 的話，請管理員幫忙。 */
export const forgot = root => asked(root, told => {
  const { mail, contact } = told, pass = fresh(), help = ask => (contact ? reach(ask, contact) : el('p', 'note', T.loginNote));
  if (!mail) return root.append(el('div', 'enter', el('h2', '', T.forgot), help(T.loginAsk), to('main', T.toLogin, '/')));
  return byMail(root, told, 'forgot', {
    title: T.forgot, note: T.forgotNote, submit: T.reset,
    inside: [field(T.newPass, pass, T.newPassNote), reveal(pass)], data: () => ({ password: pass.value }),
    after: [help(T.forgotAsk), to('', T.toLogin, '/')] });
});

/** 登入以後設定或更改 Email：先寄驗證碼到新的，輸入對了才換。 */
export async function changeMail(done) {
  const email = mailbox(), code = digits(), title = me.email ? T.emailChange : T.emailAdd, step = (inside, text, work) => dialog(title, inside, [[text, async () => { await work(); return true; }, 'main'], [T.cancel, false]]);
  if (!await step([el('label', 'f', T.emailNew, email), el('p', 'note', T.emailNote)], T.sendCode, () => call('/api/me/email/code', { email: email.value, lang: lang() }))) return;
  if (!await step([el('p', 'note reach', fill(T.sentTo, { email: email.value.trim() })), el('label', 'f', T.code, code), el('p', 'note', T.codeNote)], T.ok, () => call('/api/me/email', { email: email.value, code: code.value, lang: lang() }))) return;
  toast(T.emailSaved);
  await done();
}

/** 帳號的 Email：現在是哪一個，和更改的按鈕。 */
export const mailPart = done => [el('p', 'note reach', me.email ? fill(T.emailIs, me) : T.emailNone), me.mail && btn('small', me.email ? T.emailChange : T.emailAdd, () => changeMail(done))];

export async function change() {
  const pass = secret('new-password');
  await dialog(T.changePass, [el('label', 'f', T.newPass, pass), el('p', 'note', T.newPassNote)], [[T.save, async () => {
    if (pass.value.length < 12) throw new Problem('password');
    await call('/api/me/password', { password: pass.value });
    toast(T.passChanged);
    return true;
  }, 'main'], [T.cancel, false]]);
}

/** 手機登入碼只能操作直播。要看設定的話，補輸入一次密碼。 */
export function unlock(root, ctx) {
  const user = name(me.login), pass = secret('current-password');
  user.readOnly = true;
  pass.required = true;
  root.append(form(T.unlock, [el('p', 'note', T.unlockNote), field(T.user, user), field(T.pass, pass), reveal(pass)], T.ok, async () => {
    await api('/api/login', { login: me.login, password: pass.value });
    await ctx.reload();
  }));
}

/** 會保留哪些資料、保留多久。 */
export const kept = () => el('dl', 'kept', ...T.keep.flatMap(([a, b]) => [el('dt', '', a), el('dd', '', b)]));

/** 邀請連結（invite）和重設密碼的連結（reset）。 */
export async function link(root, kind, code) {
  let who;
  try {
    who = await api('/api/link', { kind, code });
  } catch (e) {
    if (e.code !== 'link') complain(e);
    root.append(el('div', 'enter', el('h2', '', e.code === 'link' ? T.dead : T.err.offline), el('p', 'note', e.code === 'link' ? T.deadNote : ''),
      btn('', e.code === 'link' ? T.toLogin : T.retry, () => (e.code === 'link' ? location.replace('/') : location.reload()))));
    return;
  }
  const pass = fresh();
  if (kind === 'reset') {
    const user = name(who.login);
    user.readOnly = true;
    root.append(form(fill(T.resetTitle, who), [field(T.user, user), field(T.newPass, pass, T.newPassNote), reveal(pass)], T.reset, async () => {
      await api('/api/reset', { code, password: pass.value });
      location.replace('/');
    }));
    return;
  }
  const user = name(), agree = el('input');
  Object.assign(agree, { type: 'checkbox', required: true });
  root.append(form(fill(T.hello, who), [
    el('p', 'note', T.helloNote), el('ul', 'points', ...T.risks.map(x => el('li', '', x))), el('details', '', el('summary', '', T.kept), kept()),
    el('label', 'tick', agree, T.agree), field(T.user, user, T.newUserNote), field(T.pass, pass, T.newPassNote), reveal(pass)], T.join, async () => {
    await api('/api/accept', { code, login: user.value.trim(), password: pass.value, agree: agree.checked, lang: lang() });
    location.replace('/#help');
  }));
}

// 管理頁。只有管理者用，所以只有繁體中文。前面有 Cloudflare Access，它的登入過期時，所有請求都會被它帶去登入頁（dom.js 的 api 認得出來）。
import { $, api, ask, btn, busy, copy, dialog, el, flip, keep, meter, renew, say, toast } from './dom.js';

const WORDS = {
  access: '登入已經過期，所以下面的資料停在剛才的樣子。請重新登入', noaccess: 'Cloudflare Access 還沒設定完成，請先在主機上使用 ./ctl', offline: '連不到中繼站，請檢查網路。連上之後，這一頁會自動更新',
  full: '能直播的名額已經滿了。請先到「註冊」增加名額，或關閉其他人的「允許直播」', gone: '找不到這個帳號，可能剛剛已經刪除，或已經處理過了', value: '流量上限要填 1 到 5000 的整數', text: '內容是空的，或是太長了',
  email: '這個 Email 無法使用，請檢查有沒有打錯。通知還是寄到原本的信箱', mail: '測試信寄不出去，所以沒有更改。請過幾分鐘再試一次',
  nohuman: '要先設定 Cloudflare Turnstile，才能開放註冊。請在主機的 irl-relay 資料夾執行 ./ctl turnstile，再依照畫面貼上金鑰', nomail: '註冊要寄驗證碼，所以要先設定寄信用的信箱，才能開放註冊。請在主機的 irl-relay 資料夾執行 ./ctl mail，再依照畫面貼上信箱的 SMTP 權杖', slots: '名額要在 1 到 10 之間', contact: '聯絡方式最多 100 個字', region: '請選擇對方主要在哪裡使用',
  notlive: '設定已經儲存，但 MediaMTX 還沒套用，系統會持續重試。請先查看主機的狀態', origin: '網址不正確，請從原本的網址打開' };
const PLACE = { out: '打得開 Twitch 的地方', cn: '打不開 Twitch 的地方，例如中國大陸' };
const MODE = { relay: '只用手機', obs: '手機搭配 OBS', via: '手機搭配 OBS（電腦打不開 Twitch）' };
let state = null, failed = 0, last = 0;

say.words = e => WORDS[e.code] || '中繼站發生問題，請過幾秒再試一次';

const countries = new Intl.DisplayNames(['zh-Hant-TW'], { type: 'region', fallback: 'none' });
/** Cloudflare 給的國家代號寫成中文。分不出來的時候它會給 XX 或 T1，就不寫。 */
const country = code => (/^[A-Z]{2}$/.test(code) && countries.of(code)) || '';

const gb = bytes => (bytes / 1e9).toLocaleString('en-US', { maximumFractionDigits: bytes < 1e11 ? 1 : 0 });

function when(at) {
  if (!at) return '';
  const d = new Date(at * 1000), days = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(d).setHours(0, 0, 0, 0)) / 864e5);
  return `${['今天', '昨天'][days] || `${d.getMonth() + 1}/${d.getDate()}`} ${d.toTimeString().slice(0, 5)}`;
}

async function refresh() {
  last = Date.now();
  try {
    state = await api('/api/state');
    failed = 0;
    if (renew(state.build)) return;
  } catch (e) {
    failed++;
    if (failed > 1 || !state || e.code === 'access') keep($('wrong'), e.code, () => [el('span', '', say.words(e)), e.code === 'access' && btn('small main', '重新登入', () => location.reload())]);
    return;
  }
  keep($('wrong'), state.paused, () => state.paused && '目前暫停所有人的直播。');
  draw();
}

/** 做一件事，然後重新讀一次。 */
async function post(what, data, done) {
  try {
    return await api(`/api/${what}`, data);
  } finally {
    await refresh();
    if (done && !failed) toast(done);
  }
}

/** 一格數字。part：用了幾成，會畫成一條。bad：要注意。note：下面的說明。 */
function tile(name, value, { part, bad, note } = {}) {
  const box = el('div', '', el('span', 'note', name), el('b', bad ? 'n wrong' : 'n', value));
  if (part != null) box.append(meter(part, bad || part >= 1));
  if (note) box.append(el('p', 'note', note));
  return box;
}

function row(cells) {
  return el('tr', '', ...cells.map(([label, inside, cls]) => {
    const td = el('td', cls || '', inside);
    if (label) td.dataset.l = label;
    return td;
  }));
}

/** 表格裡什麼都沒有時的那句話。橫跨整張表，才不會把第一欄撐開。 */
function none(text) {
  const tr = row([['', el('span', 'note', text)]]);
  tr.firstChild.colSpan = 5;
  return tr;
}

const light = (cls, text) => [el('span', `dot ${cls}`.trim()), text];
/** 一格寫兩行：上面是最想知道的，下面是補充。欄位少一點，平板上才排得下。 */
const two = (main, more) => [el('div', '', main), el('div', 'note', more)];

function draw() {
  const { users, guests, nodes, config, backup, version, join } = state, sum = (list, f) => list.reduce((n, x) => n + f(x), 0);
  $('version').textContent = `v${version}`;
  $('pause').textContent = state.paused ? '恢復所有直播' : '暫停所有直播';
  $('pause').className = `btn small ${state.paused ? 'main' : 'soft'}`;
  review(guests.filter(g => g.ask && !g.ask.answer).sort((a, b) => a.ask.at - b.ask.at));
  signup(join, users.filter(u => u.state !== 'disabled' && u.barred == null).length);
  idle(guests.filter(g => !g.ask || g.ask.answer), state.more);
  // line 是線路的速度，cap 是防火牆給使用者的上限。兩個都是單向，進和出分開算
  const mbps = sum(nodes, n => n.mbps), line = sum(nodes, n => n.line_mbps), cap = sum(nodes, n => n.cap_mbps), used = sum(users, u => u.used), quota = sum(users, u => u.quota_gb) * 1e9;
  const late = !backup || Date.now() / 1000 - backup > 26 * 3600, full = mbps >= cap * .9;
  keep($('sum'), [mbps, line, cap, used, quota, config, backup, late], () => [
    tile('使用者目前的頻寬', `${mbps.toFixed(1)} / ${line} Mbps`, { part: mbps / line, bad: full,
      note: full ? `已經接近使用者的上限 ${cap} Mbps，畫面可能會變差。` : `所有使用者合計最多 ${cap} Mbps，其餘保留給你自己的直播。` }),
    tile('使用者本月的流量', `${gb(used)} / ${gb(quota)} GB`, { part: quota ? used / quota : 0 }),
    tile('連線設定', config.ok ? '已生效' : '尚未生效，正在重試', { bad: !config.ok }), tile('上次備份', backup ? when(backup) : '還沒有備份', { bad: late })]);
  keep($('nodes'), [nodes, users.map(u => [u.nick, u.on, u.node])], () => nodes.map(n => row([
    ['', n.id], ['狀態', light(n.ok ? 'on' : 'bad', n.ok ? '正常運作' : '沒有回應')], ['線路速度', `${n.line_mbps} Mbps`, 'n'], ['正在直播', users.filter(u => u.on && u.node === n.id).map(u => u.nick).join('、') || '目前沒有人']])));
  $('nodes-note').textContent = nodes.length === 1 ? '目前只有一台主機，如果它停止運作，所有使用者的直播都會中斷。' : '';
  keep($('users'), users, () => (users.length ? users.map(user) : [none('還沒有人可以直播。你可以按「邀請使用者」產生邀請連結，或是開放註冊，再決定誰能直播。')]));
}

const facts = pairs => el('dl', 'facts', ...pairs.filter(([, x]) => x).flatMap(([a, b]) => [el('dt', '', a), el('dd', '', b)]));

/** 怎麼寫信給對方，和申請的時候填了什麼。 */
const mailto = email => email && Object.assign(el('a', '', email), { href: `mailto:${email}` });
function said({ twitch, about, contact }) {
  const a = Object.assign(el('a', '', `twitch.tv/${twitch}`), { href: `https://www.twitch.tv/${twitch}`, target: '_blank', rel: 'noreferrer' });
  return [['Twitch 頻道', a], ['想怎麼使用', about], ['聯絡方式', contact]];
}

/** 等審核的申請。分頁的標題也會寫有幾件，開著別的分頁也看得到。 */
function review(list) {
  document.title = list.length ? `（${list.length}）中繼站管理` : '中繼站管理';
  $('waiting').hidden = !list.length;
  keep($('waiting'), list, () => [el('h2', '', `等你審核的申請（${list.length}）`), el('ul', 'asks', ...list.map(g => el('li', '',
    el('h3', '', g.login, el('span', 'note', [`${when(g.ask.at)} 送出`, country(g.country)].filter(Boolean).join('，'))), facts([...said(g.ask), ['Email', mailto(g.email)]]),
    el('div', 'tools', btn('small main', '同意', () => approve(g)), btn('small', '不同意', () => refuse(g)), btn('small soft', '刪除帳號', () => remove(g, g.login))))))]);
}

/** 「允許直播」的開關。撥了之後取消，就會撥回去。 */
function allow(u) {
  const box = flip(Boolean(u.state) && u.barred == null, on => (!on ? halt(u) : u.state ? resume(u) : approve(u)));
  box.setAttribute('aria-label', `允許「${u.nick || u.login}」直播`);
  return box;
}

/** 讓只註冊的人可以直播。有申請過就是同意申請。 */
async function approve(g) {
  const where = places(g.country === 'CN' ? 'cn' : 'out'), asks = g.ask && !g.ask.answer;
  return await dialog(asks ? `要同意「${g.login}」的申請嗎？` : `要讓「${g.login}」直播嗎？`, [el('p', '', `對方的網站會自動變成完整版，接著就能設定手機、開始直播。${g.email ? '系統也會寄信通知對方。' : ''}`), el('label', 'f', '對方主要在哪裡使用', where)], [
    [asks ? '同意' : '允許直播', async () => { await post('approve', { who: g.who, region: where.value }, asks ? '已同意' : '已允許直播'); return true; }, 'main'], ['取消', false]]) === true;
}

/** 之前暫停過的人，恢復直播。 */
const resume = ({ who }) => post('approve', { who }, '已允許直播');

/** 暫停一個人的直播。帳號和設定都留著。 */
async function halt(u) {
  const why = reason();
  return await dialog(`要暫停「${u.nick}」的直播嗎？`, [el('p', '', `${u.mode === 'obs' ? '對方的手機會無法連線。對方的 OBS 是直接送到 Twitch，所以 OBS 的直播不會停止，只是收不到手機的畫面。' : '對方的手機會無法連線，正在進行的直播也會立刻結束。'}帳號、設定和連線碼都會保留，之後隨時可以再打開。`), el('label', 'f', '原因', why), el('p', 'note', `對方會${u.email ? '收到信，也會在「直播」頁' : '在「直播」頁'}看到你寫的原因。`)], [
    ['暫停直播', async () => { await post('bar', { who: u.who, reason: why.value }, '已暫停'); return true; }, 'main'], ['取消', false]]) === true;
}

/** 寫給對方看的原因。 */
const reason = () => Object.assign(el('input'), { type: 'text', maxLength: 200, autocomplete: 'off', placeholder: '可以不填' });

async function refuse(g) {
  const why = reason();
  await dialog(`要回覆「${g.login}」不同意嗎？`, [el('label', 'f', '原因', why), el('p', 'note', `對方會${g.email ? '收到信，也會' : ''}看到你寫的原因，而且可以修改內容後再申請一次。`)], [
    ['不同意', async () => { await post('refuse', { who: g.who, reason: why.value }, '已回覆'); return true; }, 'main'], ['取消', false]]);
}

async function remove({ who }, name) {
  if (await ask([`要刪除「${name}」嗎？`, '對方的帳號、申請的內容、設定、紀錄和連線碼都會刪除，而且無法復原。'], '刪除', '取消', '')) await post('delete', { who }, '已刪除');
}

/** 對方主要在哪裡使用。 */
function places(value) {
  const s = el('select');
  for (const [v, text] of Object.entries(PLACE)) s.append(Object.assign(el('option', '', text), { value: v }));
  s.value = value;
  return s;
}

/** 註冊的人數不限制，但是驗證碼的信有上限：有人惡意一直註冊的話，寄信用的信箱才不會被停用。 */
const letters = ([sent, most]) => (sent < most
  ? el('p', 'note', `最近 24 小時寄出 ${sent} 封註冊用的驗證碼，最多可以寄 ${most} 封。`)
  : el('p', 'wrong', `最近 24 小時已經寄出 ${sent} 封註冊用的驗證碼，達到上限了。暫時沒有人能註冊，過一段時間會自動恢復。`));

/** 開不開放註冊、有幾個名額、別人怎麼聯絡管理員、有人申請時通知誰。 */
function signup(join, taken) {
  const { mail } = state;
  keep($('door'), [join, taken, mail], () => {
    const slots = el('select'), notice = Object.assign(el('input'), { type: 'email', maxLength: 254, value: join.notice, autocomplete: 'email', placeholder: join.owner }), contact = Object.assign(el('input'), { type: 'text', maxLength: 100, value: join.contact, autocomplete: 'off', placeholder: '例如 Email 或 Discord 帳號' });
    for (let n = 1; n <= Math.max(join.most, join.slots); n++) slots.append(Object.assign(el('option', '', `${n} 位`), { value: n }));
    slots.value = join.slots;
    slots.onchange = () => busy(slots, () => post('join', { slots: Number(slots.value) }, '已儲存'));
    const open = join.on && !join.lack, turn = btn(`small ${join.on ? '' : 'main'}`, join.on ? '停止開放註冊' : '開放註冊', () => post('join', { on: !join.on }, join.on ? '已停止開放註冊' : '已開放註冊'));
    turn.disabled = !join.on && !!join.lack;
    return [
      el('div', '', el('p', '', ...light(open ? 'on' : '', open ? '目前開放註冊' : '目前沒有開放註冊')),
        el('p', 'note', join.lack ? `${WORDS[join.lack]}。` : `${open ? '' : '開放之後，'}任何人都可以在首頁註冊，並用示範資料試用，人數沒有限制。能不能直播，還是由你決定。`),
        open && letters(join.letters),
        mail && el('p', 'wrong', `${when(mail.at)} 有一封信寄不出去（${mail.why}），之後也還沒有寄成功過。這時候沒有人能註冊或重設密碼，請確認寄信用的權杖還有效。`), turn),
      el('div', '', el('p', 'f', '首頁的網址'), el('p', 'url n', join.link), el('p', 'note', '打開就能看到介紹，也可以在這裡註冊和登入。'), btn('small', '複製網址', async () => { toast(await copy(join.link) ? '已複製' : '無法自動複製，請手動選取網址'); })),
      el('div', '', el('label', 'f', '最多讓幾位使用者直播', slots), el('p', 'note', `目前使用了 ${taken} 個名額，包含還沒接受邀請的人，不包含暫停直播的人。所有人一起分享線路，同時直播的人越多，每個人能用的速度越少。`)),
      el('div', '', el('label', 'f', '你的聯絡方式', contact), el('p', 'note', `會顯示在首頁和註冊頁，任何人都看得到。${join.reply ? `留空的話，會顯示 ${join.reply}。` : '不想公開的話，請留空。'}`), btn('small', '儲存', () => post('join', { contact: contact.value }, '已儲存'))),
      join.owner && el('div', '', el('label', 'f', '有人申請直播時，通知寄到', notice), el('p', 'note', `請填你平常收信的信箱，每次只會寄一封。留空的話，會寄到 ${join.owner}。`),
        btn('small', '儲存，並寄一封測試信', () => post('join', { notice: notice.value }, '已儲存。測試信寄出去了，請到信箱看看')))].filter(Boolean);
  });
}

/** 只有註冊、沒有在等審核的人，新的在上面。more：還有幾個人沒有列出來。又有人註冊的時候只換名單，展開的不會收起來。 */
function idle(list, more) {
  $('others').hidden = !list.length;
  $('others').firstElementChild.textContent = `只有註冊、還不能直播的人（${list.length + more}）`;
  $('rest').hidden = !more;
  $('rest').textContent = `人數很多，所以這裡只列出最近使用過的 ${list.length} 位。沒有列出來的人申請直播時，一樣會出現在這一頁的最上面。`;
  keep($('guests'), list, () => list.map(g => row([['', two(g.login, country(g.country) || '不清楚在哪裡')], ['允許直播', allow(g), 'may'], ['狀態', g.ask ? '申請沒有通過' : '還沒申請'], ['上次使用', two(when(g.seen), `${when(g.at)} 註冊`), 'n'], ['', el('div', 'tools', btn('small', '管理', () => manage(g)))]])));
}

/** 直播中的人，電腦那一段常常斷線的話也要說：有人來問的時候，才知道是他那邊的網路。次數跟對方自己看到的一樣（model.js 的 OFTEN）。 */
const onair = u => (u.drops < 3 ? light('on', '直播中') : [...light('care', '直播中，電腦的網路不穩'), el('div', 'note', `最近 10 分鐘，OBS 斷線 ${u.drops} 次`)]);

/** 能直播的人。名字後面是第幾位：只是照順序數，刪掉一個人，後面的就往前補，不會跳號。 */
function user(u, i) {
  const now = u.state === 'invited' ? light('', '等待接受邀請') : u.state === 'disabled' ? light('', '已停用') : u.barred != null ? light('', '已暫停') : u.on ? onair(u) : u.phone ? light('', '手機已連上，尚未開始直播') : light('', '未直播');
  return row([['', [u.nick, el('span', 'note', ` #${i + 1}`)]], ['允許直播', u.state === 'disabled' ? '不能直播' : allow(u), 'may'], ['狀態', two(now, u.state === 'invited' ? '還沒有設定手機' : MODE[u.mode])],
    ['本月流量', two(`${gb(u.used)} / ${gb(u.quota_gb * 1e9)} GB`, u.last ? (u.on ? `${when(u.last)} 開始直播` : `上次直播：${when(u.last)}`) : '還沒直播過'), 'n'], ['', el('div', 'tools', btn('small', '管理', () => manage(u)))]]);
}

/** 能對一個帳號做的事：[名稱, 會怎麼樣, 要做什麼, 很難反悔]。很難反悔的平常不搶眼，選到時才變紅，按下去還會再問一次。 */
function actions(u) {
  const { who } = u, name = u.nick || u.login, active = u.state === 'active', guest = !u.state;
  const link = async () => {
    if (u.state !== 'invited' && !await ask([`要重設「${name}」的密碼嗎？`, '系統會產生一個只能使用一次的連結，之前的連結會失效。對方設定新密碼之後，其他裝置都會登出。'], '產生連結', '取消')) return;
    const { kind, link: url } = await post('again', { who });
    await give(kind === 'reset' ? '重設密碼的連結' : '新的邀請連結', url);
  };
  if (u.state === 'disabled' || guest) return [guest && ['重設密碼', '產生一個連結，讓對方設定新密碼。', link], ['刪除帳號', '清除對方的所有資料，無法復原。', () => remove(u, name), true]].filter(Boolean);
  return [
    active ? ['重設密碼', '產生一個連結，讓對方設定新密碼。', link] : ['重新邀請', '產生新的邀請連結，之前的連結會失效。', link],
    ['流量上限', `目前每個月最多 ${gb(u.quota_gb * 1e9)} GB。`, () => limit(u)],
    active && ['重設連線碼', '懷疑連線碼外流時使用。對方的手機和電腦都要重新設定。', async () => {
      if (await ask([`要重設「${name}」的連線碼嗎？`, '如果對方正在直播，會立刻斷線。重設之後，對方的手機和電腦都要重新匯入設定。'], '重設連線碼', '取消', '')) await post('reset', { who }, '已重設，舊的連線碼都已經失效');
    }, true],
    ['停用帳號', '對方會立刻斷線並登出，之後才能刪除。如果只是不想讓對方直播，關閉「允許直播」就好。', async () => {
      if (await ask([`要停用「${name}」嗎？`, '對方會立刻斷線並登出，所有裝置也都會失效。之後想再使用，必須重新邀請或重新註冊。'], '停用', '取消', '')) await post('disable', { who }, '已停用');
    }, true]].filter(Boolean);
}

/** 一個帳號的資料，和能對它做的事。選了一項，先關掉這個視窗再做。 */
async function manage(u) {
  let work = null;
  const list = actions(u).map(([name, note, does, risk]) => {
    const b = el('button', risk ? 'item risk' : 'item', el('strong', '', name), el('span', 'note', note));
    b.type = 'button';
    b.onclick = () => { work = does; b.closest('dialog').close(); };
    return b;
  });
  await dialog(u.nick || u.login, [facts([...(u.ask ? said(u.ask) : []), ['Email', mailto(u.email)], ['主要在哪裡使用', PLACE[u.region]], ['沒有通過的原因', u.ask && u.ask.answer === 'no' && u.ask.reason], ['暫停的原因', u.barred]]), el('div', 'menu', ...list),
    u.state && el('p', 'note', `只還原這個人的備份時，要用的代號是 ${u.who}。`)].filter(Boolean), [['關閉', true]]);
  if (work) await work();
}

const give = (title, link) => dialog(title, [el('p', '', '請把這個連結傳給對方。連結 72 小時內有效，而且只能使用一次。'), el('p', 'url n', link)], [
  ['複製連結', async () => { toast(await copy(link) ? '已複製' : '無法自動複製，請手動選取連結'); }, 'main'], ['關閉', true]]);

function limit(u) {
  const input = Object.assign(el('input'), { type: 'number', min: 1, max: 5000, step: 1, value: u.quota_gb, inputMode: 'numeric' });
  return dialog(`「${u.nick}」每個月的流量上限`, [el('label', 'f', '上限（GB）', input), el('p', 'note', '直播 1 小時大約使用 4.5 GB，接收和送出都計算在內。如果電腦打不開 Twitch，畫面會多經過中繼站一次，大約使用 9 GB。選擇每秒 60 格的話，再多兩成。達到上限時，正在進行的直播不會中斷，但無法再開始下一場。')], [
    ['儲存', async () => { await post('quota', { who: u.who, gb: Number(input.value) }, '已儲存'); return true; }, 'main'], ['取消', false]]);
}

$('invite').onclick = () => busy($('invite'), async () => {
  const nick = Object.assign(el('input'), { type: 'text', maxLength: 24, autocomplete: 'off', placeholder: '不需要填寫本名' }), where = places('out');
  let link = '';
  await dialog('邀請使用者', [el('p', '', '接受邀請的人不用申請，設定好手機就能直播。'), el('label', 'f', '暱稱', nick), el('label', 'f', '對方主要在哪裡使用', where)], [
    ['產生邀請連結', async () => { ({ link } = await post('invite', { nick: nick.value, region: where.value })); return true; }, 'main'], ['取消', false]]);
  if (link) await give('邀請連結', link);
});

$('pause').onclick = () => busy($('pause'), async () => {
  if (!state) return;
  const on = !state.paused;
  if (on && !await ask(['要暫停所有人的直播嗎？', '使用者的手機會無法連線，由中繼站送到 Twitch 的直播會立刻結束。搭配 OBS、由使用者自己的電腦直接送到 Twitch 的直播不會停止，只是收不到手機的畫面。'], '暫停所有直播', '取消', '')) return;
  await post('pause', { on }, on ? '已暫停所有直播' : '已恢復所有直播');
});

setInterval(() => { if (!document.hidden || Date.now() - last > 55_000) refresh(); }, 5000);      // 切到別的分頁時一分鐘看一次，標題上才會有新的申請
document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
refresh();

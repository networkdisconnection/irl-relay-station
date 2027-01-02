// 把後端的狀態變成畫面上的字、顏色、按鈕。只算，不碰畫面，所以每一種狀態都測得到（tests/web/check.mjs）。
// 直播方式（s.mode）：relay 只用手機；obs 搭配電腦的 OBS；via 也是搭配 OBS，但電腦打不開 Twitch，畫面要送回中繼站再到 Twitch。
import { dur, fill, mbps } from './text.js';

const OFTEN = 3;                                     // 十分鐘裡斷線這麼多次，就算現在是通的，也要說
const LAST = 4;                                      // 秒。Twitch 收到之後，多久才到觀眾那裡。這裡量不到，用的是低延遲模式量到的一般值
const TONE = { ok: 'go', drops: 'care', blind: 'care', low: 'care', late: 'care', frozen: 'care', noobs: 'care', join: 'care', codec: 'care', mute: 'care', nopass: 'care', bonded: 'care', badcode: 'care', astray: 'care', badprog: 'stop', noprog: 'stop',
  nopull: 'stop', lost: 'stop', silent: 'stop', twitch: 'stop', away: 'rest', absent: 'rest', ending: 'rest', trying: 'rest', trial: 'rest', passed: 'go', soon: 'go' };

/** 這種走法該說的話。via 只寫了跟 obs 不一樣的那幾句。 */
const said = (T, mode, k) => (mode === 'via' && T.via[k]) || T[mode === 'relay' ? 'relay' : 'obs'][k] || T.both[k];

/** 可以從這裡叫 OBS 開始和停止。 */
const full = s => Boolean(s.agent && s.agent.full);

/** 只有控制頁沒有連上：OBS 收得到手機的畫面，或已經把畫面送回來了，所以不是電腦關機或斷網。 */
const blind = s => s.mode !== 'relay' && !s.agent && Boolean(s.obs || s.prog);

/** 暫離的時候，觀眾看到的是中繼站的「馬上回來」，不是 OBS 的「暫離」場景。 */
const carded = s => s.mode === 'via' && !(s.agent && s.agent.scene === 'away');

/**
 * 觀眾大約晚幾秒看到。前面每一段都是真正在用的緩衝；網路在排隊的話，封包走的時間比緩衝久，就用那個。最後一段（到了 Twitch 之後）是估計的。
 * 回傳 {secs: 一共, parts: [[哪一段, 秒], …]}；還沒有開始直播、或缺了哪一段，就不知道。
 */
export function behind(s) {
  const legs = [['phone', s.phone], ...(s.mode === 'relay' ? [] : [['obs', s.obs]]), ...(s.mode === 'via' ? [['prog', s.prog]] : [])];
  if (s.air !== 'on' || legs.some(([, x]) => !x || !x.wait)) return null;
  const parts = [...legs.map(([k, x]) => [k, Math.round(Math.max(x.wait, x.rtt || 0) / 100) / 10]), ['seen', LAST]];
  return { secs: Math.round(parts.reduce((n, [, secs]) => n + secs, 0)), parts };
}

/** 封包在手機的網路裡排隊：走的時間比緩衝還久，所以畫面晚到了。 */
const queued = s => s.state === 'low' && Boolean(s.phone && s.phone.wait && s.phone.rtt > s.phone.wait && behind(s));

/** 手機、線路、OBS、Twitch 通了沒有。mark：ok、bad、空白＝還在等。loose：不好也可以完成試播。 */
export function checks(s, T) {
  const C = T.check, p = s.phone, g = s.prog, via = s.mode === 'via', out = [], refused = s.refused ? said(T, s.mode, s.refused)[1] : '';
  const add = (id, mark, sub, loose = false) => out.push({ id, mark, title: C[id][mark === 'ok' ? 2 : mark === 'bad' ? 3 : 0], sub: sub || (mark ? '' : C[id][1]), loose });
  /** 看了一分鐘的結果。more：不夠好的話，可以怎麼做。 */
  const tested = (x, line, more) => {
    if (line.secs < 60) return ['', fill(C.testing, { n: 60 - line.secs })];
    const speed = { mbps: mbps(line.kbps) }, data = x.rtt != null ? fill(C.data, { rtt: x.rtt, loss: x.loss ?? 0 }) : '';
    return line.good ? ['ok', line.kbps < (x.tracks.includes('H265') ? 2400 : 3500) ? fill(C.fair, speed) : data] : ['bad', `${line.slow ? fill(C.slow, speed) : data ? data + '。' : ''}${more}`];
  };

  if (!p) add('phone', refused ? 'bad' : '', refused);
  else if (!p.tracks.length) add('phone', '', C.looking);
  else if (!p.ok) add('phone', 'bad', T.both[p.wrong][1]);
  else add('phone', 'ok', `${p.size ? p.size[1] + 'p' + T.and : ''}${mbps(p.kbps)} Mbps${!p.nets ? '' : p.nets.length > 1 ? T.and + fill(C.nets, { n: p.nets.length }) : `。${C.only}`}`);
  if (!p || !s.line) add('line', '', '', true);
  else add('line', ...tested(p, s.line, s.backup && p.kind === 'srt' ? C.backup : C.lower), true);

  if (s.mode !== 'relay') {
    if (!s.agent) add('obs', blind(s) ? 'bad' : '', blind(s) ? C.blind : '', via);
    else add('obs', p && !s.obs ? '' : 'ok', p && !s.obs ? C.pull : full(s) ? C.full : C.part, via);
  }
  if (via) {
    if (!g) add('prog', p && refused ? 'bad' : '', p && refused ? refused : s.agent && s.agent.streaming ? C.sent : '');
    else if (!g.tracks.length) add('prog', '', C.looking);
    else if (!g.ok) add('prog', 'bad', T.via.badprog[1]);
    else add('prog', ...(g.line ? tested(g, g.line, C.pc) : ['', C.looking]), true);
  }
  if (s.mode !== 'obs') add('twitch', { forwarding: 'ok', error: 'bad' }[s.out] || '', s.out === 'error' ? C.key : '');
  return out;
}

/** 試播可以按完成了嗎。 */
export const passable = list => list.every(c => c.loose || c.mark === 'ok');

/** 同一個狀態底下，還要再分的情況。 */
function kind(s, T) {
  const p = s.phone, g = s.prog, via = s.mode === 'via', waiting = !p || (via && !g);
  if (s.air === 'trial') return waiting ? s.refused || 'trying' : checks(s, T).every(c => c.mark === 'ok') ? 'passed' : 'trial';
  if (s.block) return s.block;                      // 管理員暫停的話，正在播的時候也要說：OBS 可能還在自己送到 Twitch
  if (s.air === 'on') {
    if (s.state === 'lost' && s.gone == null) return 'silent';
    if (s.state === 'ok' && often(s)) return 'drops';
    if (queued(s)) return 'late';
    return ['ok', 'noobs'].includes(s.state) && blind(s) ? 'blind' : s.state;
  }
  if (!s.pc) return 'nopc';
  if (waiting && s.refused) return s.refused;      // 手機或電腦連過來了，但是被拒絕
  if (via) {
    if (!s.tried) return 'untried';
    if (s.state === 'astray') return 'astray';
    if (g && g.tracks.length) {                    // OBS 已經在送了
      if (!g.ok) return 'badprog';
      if (s.auto && !s.hold) return 'soon';
      if (p && p.ok) return 'pushing';
    }
  }
  if (s.state === 'nophone') return s.state;
  if (s.state !== 'obs0' && p && p.wrong) return p.wrong;
  if (s.mode !== 'relay') return !s.agent ? (blind(s) ? 'blind0' : 'obs0') : !full(s) ? 'level' : s.obs ? 'ready' : 'wiring';
  if (!s.tried) return 'untried';
  const alone = s.auto && !s.hold;                 // 按開始就會自動開播
  return p ? (alone ? 'soon' : 'pushing') : alone ? 'ready' : 'manual';
}

/** 電腦那一段常常斷線。 */
const often = s => s.mode !== 'relay' && s.drops >= OFTEN;

/** 這一場先改用手機播，現在可以改回電腦的 OBS 了嗎。 */
const back = s => s.solo === 'via' && (full(s) || Boolean(s.prog && s.prog.ok));

/** 按鈕：[動作, 是不是主要的, 不能按]。 */
function buttons(k, s, T) {
  const relay = s.mode === 'relay', via = s.mode === 'via', good = Boolean(s.phone && s.phone.ok) && (!via || full(s) || Boolean(s.prog && s.prog.ok));
  if (s.air === 'trial') return [['tried', 1, !passable(checks(s, T))], ...(blind(s) ? [['mend', 0]] : []), ['untrial', 0]];
  if (s.air === 'on') {
    const stop = ['stop', 0, s.mode === 'obs' && !full(s)];
    if (k === 'noprog') return [['solo', 1], ...(full(s) ? [['again', 0]] : []), stop];
    if (['noobs', 'nopull', 'badprog'].includes(k)) return [['solo', 1], stop];
    if (k === 'ending') return [['stopnow', 1]];
    if (k === 'blind' && !via) return [['mend', 1], ['solo', 0], stop];           // OBS 自己送到 Twitch，這裡什麼都控制不了
    if (['twitch', 'paused', 'barred'].includes(k)) return [['stop', 1, stop[2]]];
    const main = k === 'away' ? 'back' : !relay && s.agent && ['open', 'end'].includes(s.agent.scene) ? 'scene' : 'away';
    const other = blind(s) && ['blind', 'away'].includes(k) ? [['mend', 0]] : back(s) ? [['pc', 0]] : often(s) && ['drops', 'join'].includes(k) ? [['solo', 0]] : [];
    return [[main, 1], ...other, stop];
  }
  const refused = [[s.phone ? 'setobs' : 'setph', 1], s.mode === 'obs' ? ['start', 0, 1] : ['trial', 0]];         // 也可能是別人的手機，所以還是可以試播
  const fixpc = [['setobs', 1], ['start', 0, 1]];
  return {
    ready: relay ? [['trial', 1]] : [['start', 1]], wiring: [['start', 1]], manual: [['start', 1, 1], ['trial', 0]], untried: good ? [['trial', 1], ['start', 0]] : [['trial', 1]],
    pushing: [['start', 1, !good]], notarget: [['setkey', 1]], nophone: [['setph', 1], ['start', 0, 1]], nopass: refused, bonded: [['setph', 1], refused[1]], badcode: refused, nopc: [['setobs', 1], ['relay', 0]], obs0: fixpc, blind0: [['mend', 1], fixpc[1]], astray: fixpc, badprog: fixpc,
  }[k] || [['start', 1, 1]];
}

/** 一站一站的路線。via 會經過中繼站兩次。每一站、每一段的狀態見 route.js。 */
function route(k, s, T) {
  const V = T.val, S = T.stop3, p = s.phone, g = s.prog, a = s.agent, on = s.air === 'on', via = s.mode === 'via', silent = ['lost', 'silent'].includes(k), nothing = ['noprog', 'badprog', 'ending'].includes(k);
  const shaky = x => Boolean(x && ((x.rtt || 0) > 200 || (x.loss || 0) > 10)), weak = k === 'low' || k === 'late' || shaky(p), sent = { forwarding: 'ok', error: 'down' }[s.out];
  const card = on && s.mode === 'relay' && (silent || ['ending', 'away', 'codec', 'mute'].includes(k));
  const first = silent ? 'down' : !p ? 'off' : weak ? 'weak' : 'ok';
  const stops = [
    [S.phone, silent ? V.none : p ? `${mbps(p.kbps)} Mbps` : k === 'ending' && !via ? V.stopped : V.wait, first],
    [S.relay, card ? V.card : silent ? V.again : !p ? V.norm : weak ? V.weak : V.line, first === 'weak' ? 'weak' : 'ok']];
  const legs = [first];
  const loose = k === 'drops';                       // 電腦的兩邊都標成不穩
  if (s.mode !== 'relay') {
    legs.push(a || s.obs ? ((s.obs || !p) && !loose ? 'ok' : 'weak') : on ? 'weak' : 'off');
    stops.push([S.obs, a ? T.scene[a.scene] : blind(s) ? V.blind : on ? V.unk : V.off, a && !loose ? 'ok' : on || blind(s) ? 'weak' : 'off']);
  }
  if (via) {
    const came = g && !nothing ? (loose || shaky(g) ? 'weak' : 'ok') : '';
    legs.push(came || (on ? 'down' : 'off'));
    stops.push([S.relay, came === 'weak' ? V.weak : came ? `${mbps(g.kbps)} Mbps` : on ? V.card : V.wait, came || (on ? 'ok' : 'off')]);
  }
  // OBS 自己送到 Twitch 的話，控制頁不見了就看不到，只知道可能還在播
  const end = s.air === 'off' ? 'off' : s.mode === 'obs' ? (a ? 'ok' : 'weak') : sent || (on ? 'ok' : 'off');
  legs.push(end);
  stops.push([S.twitch, end === 'down' ? V.bad : on ? (end === 'weak' ? V.may : V.on) : s.air === 'trial' ? (sent ? V.test : V.wait) : V.idle, end]);
  return { stops: stops.map(([name, val, now]) => ({ name, val, s: now })), legs };
}

/** 直播頁最上面那塊看板。stale＝這一頁多久沒收到消息了（秒），0 代表正常。 */
export function look(s, T, stale = 0) {
  if (!s) return { key: 'loading', tone: 'idle', title: T.both.loading[0], sub: T.both.loading[1], stops: [], legs: [], acts: [] };
  const k = kind(s, T), late = behind(s), left = { left: dur(s.left || 0, T) }, scene = s.mode === 'relay' ? T.sees.brb : T.sees[s.agent ? s.agent.scene : ''];
  let [title, sub] = said(T, s.mode, k) || T.both.loading;
  if (k === 'away' && carded(s)) sub = T.awayCard[s.agent ? 1 : 0];
  sub = fill(sub, { dur: dur(s.at - (s.since || s.at), T), mbps: mbps(s.phone ? s.phone.kbps : 0), gone: dur(s.gone || 0, T), scene, n: k === 'late' ? late.secs : s.drops, ...left });
  if (late && (k === 'ok' || (k === 'blind' && s.mode === 'via'))) sub += fill(T.behind, { n: late.secs });
  if (k === 'ok' && s.solo) sub += s.solo === 'obs' ? T.soloNote : back(s) ? T.soloBack : T.soloWait;
  if (k === 'noprog' && s.left != null) sub += fill(T.leftNote, left);
  if (k === 'barred' && s.reason) sub += `\n${fill(T.reason, s)}`;
  const { stops, legs } = route(k, s, T), dim = x => (stale && x !== 'off' ? 'weak' : x);
  let acts = buttons(k, s, T).map(([act, main, off]) => ({ act, main: Boolean(main), off: Boolean(off) })), tone = TONE[k] || 'idle';
  if (stale) {
    [title, sub] = T.both.stale;
    sub = fill(sub, { gone: dur(stale, T) });
    acts = acts.map(a => ({ ...a, off: true }));
    tone = 'idle';
  }
  return { key: stale ? 'stale' : k, tone, title, sub, stops: stops.map(x => ({ ...x, s: dim(x.s) })), legs: legs.map(dim), acts };
}

/** 時間軸的一行。e 來自後端的 timeline()：{at, to, kind, n, secs, info}。 */
export function happened(e, T, t) {
  const words = T.ev[e.kind];
  let what = typeof words === 'string' ? words : words ? words[e.info.by] || Object.values(words)[0] : e.kind;
  if (e.kind === 'late') what = fill(what, { n: e.info.secs });
  if (e.kind === 'order') what = fill(what, { word: e.info.word, why: T.err[e.info.why] || T.err.server });
  if (e.kind === 'away' && e.info.card) what = fill(T.unmoved, { what, why: T.err[e.info.card] || T.err.server });
  if (e.n > 1) what = fill(T.times, { what, n: e.n });
  if (e.secs > 0 && e.kind !== 'late') what = fill(T.total, { what, dur: dur(e.secs, T) });
  const ago = t - e.to;
  return { what, ago: ago < 10 ? T.now : ago < 120 ? fill(T.ago, { t: dur(ago, T) }) : '' };
}

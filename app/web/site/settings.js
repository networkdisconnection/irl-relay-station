// 設定頁：播出方式、金鑰、聊天室、各個設備的碼、密碼。電腦上分成左右兩欄。
import { ask, btn, el, meter, Problem, toast } from './dom.js';
import { change, kept, mailPart, reach } from './enter.js';
import { choose, commands, input, radios, room as named, toggle } from './parts.js';
import { card } from './picture.js';
import { call, load, me, secret } from './session.js';
import { called, day, fill, gb, T } from './text.js';

/** 換一把 Twitch 金鑰，或刪除。懶人包也用這一個。done：做完之後要做什麼。 */
export function target(done) {
  const key = secret('off'), form = el('form');
  key.maxLength = 120;
  const put = btn('small main', T.save, async () => {
    if (!key.value.trim()) return key.focus();
    await call('/api/me/target', { key: key.value });
    key.value = '';
    await load();
    toast(T.keySaved);
    done();
  });
  form.onsubmit = e => { e.preventDefault(); put.click(); };
  form.append(el('label', 'f', T.keyField, key), put);
  if (!me.target) return form;
  return [el('p', '', fill(T.keyHave, { last4: me.target })), el('details', '', el('summary', '', T.keyChange), form, btn('small soft', T.keyDelete, async () => {
    if (!await ask(T.askKey, T.keyDelete, T.cancel, '')) return;
    await call('/api/me/target', { key: null });
    await load();
    toast(T.keyGone);
    done();
  }))];
}

/** first：換頁之前就先要的裝置清單（app.js）。 */
export function settings(root, ctx, first) {
  const { feed, go, reload } = ctx, busy = feed.state && feed.state.air !== 'off';
  const save = async change => {
    await call('/api/me/settings', change);
    await load();
    feed.ask();                                      // 走法、聊天室改了，直播頁也要知道
    toast(T.saved);
  };
  const part = (label, note, inside) => el('div', 'part', el('h2', '', label), note ? el('p', 'note', note) : null, inside);

  const use = el('div');
  function used() {
    const s = feed.state;
    if (!s || use.childElementCount) return;
    use.append(el('p', 'note', fill(T.used2, { n: gb(s.used.month), max: gb(s.used.quota) })), meter(s.used.month / s.used.quota));
  }

  const room = input('text', me.settings.twitch, 100), key = el('div');
  room.autocapitalize = 'none';
  room.setAttribute('aria-label', T.room);
  const showKey = () => key.replaceChildren(...[me.target ? target(showKey) : [el('p', 'note', T.keyNone), btn('small', T.toHelp, () => go('help', 'key'))]].flat());
  showKey();

  const list = el('div');
  async function keys(got) {
    const have = (await (got || call('/api/me/keys'))).keys;
    list.replaceChildren(have.length ? el('ul', 'keys', ...have.map(k => el('li', '', el('strong', '', called(k.label)),
      el('span', 'note', [called(k.label) === T.kind[k.kind] ? '' : T.kind[k.kind], fill(T.made, { day: day(k.created_at) }), k.used_at ? fill(T.used, { day: day(k.used_at) }) : T.unused].filter(Boolean).join('，')),
      btn('small soft', T.revoke, async () => {
        const [title, text] = T.askRevoke;
        if (!await ask([fill(title, { label: called(k.label) }), text], T.revoke, T.cancel, '')) return;
        await call('/api/me/revoke', { name: k.name });
        toast(T.revoked);
        await keys();
      })))) : el('p', 'note', T.keysNone));
  }

  root.className = 'set';
  root.append(
    el('div', 'half', el('section', '', part(T.sLive, busy ? T.onair : '', el('div', '', use,
      radios(T.mode, T.modeOpt, me.mode, async mode => { try { await save({ mode }); } finally { await reload(); } }, 'cards', busy),
      me.mode === 'obs' ? null : toggle(me.mode === 'via' ? T.autoVia : T.auto, T.autoNote, me.auto, auto => save({ auto })),
      choose(T.offair, T.offairOpt, me.offair, v => save({ offair: Number(v) })),
      me.mode === 'obs' ? null : card(busy, save))))),
    el('div', 'half',
      el('section', '', part(T.key, '', key),
        part(T.room, T.roomNote, el('div', '', room, btn('small', T.save, () => save({ twitch: named(room.value) })))),
        toggle(T.orders, T.ordersNote, me.settings.orders, async orders => {
          if (orders && !me.settings.twitch) {
            room.focus();
            throw new Problem('noroom');
          }
          await save({ orders });
        }), commands(me.mode !== 'relay')),
      el('section', '', part(T.keys, T.keysNote, list)),
      el('section', '', toggle(T.china, T.chinaNote, me.settings.china, china => save({ china })),
        (me.email || me.mail) && el('div', 'part', el('h2', '', T.email), ...mailPart(reload)),
        part(T.pass, '', btn('small', T.changePass, change)),
        me.contact && part(T.report[0], '', reach(T.report[1], me.contact)),
        el('details', '', el('summary', '', T.kept), kept()))));

  const off = feed.listen(used);
  used();
  keys(first).catch(() => list.replaceChildren(btn('small', T.retry, () => keys())));
  return off;
}

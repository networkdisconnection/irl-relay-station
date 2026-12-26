// 申請直播，和還不能直播的人自己的帳號。申請到哪裡了，寫在每一頁最上面（app.js 的 progress）。
import { ask, btn, el, toast } from './dom.js';
import { change, field, form, kept, mailPart, reach } from './enter.js';
import { input, room } from './parts.js';
import { call, me } from './session.js';
import { day, fill, lang, T } from './text.js';

export function apply(root, { reload }) {
  const { ask: was } = me, agree = el('input'), box = {};
  const fields = [['twitch', 'text', 200], ['about', 'long', 300], ['contact', 'text', 100]].flatMap(([k, kind, most]) => {
    const free = k === 'contact' && me.email;        // 有 Email 就聯絡得到，可以不填
    box[k] = Object.assign(input(kind, was ? was[k] : '', most), { required: !free });
    return field(T.form[k][0], box[k], free ? T.contactNote : T.form[k][1]);
  });
  box.twitch.autocapitalize = 'none';
  Object.assign(agree, { type: 'checkbox', required: true });
  root.className = 'set';
  root.append(
    form(T.apply, [el('p', 'note', T.applyNote), me.full && el('p', 'note', T.applyFull), ...fields, el('ul', 'points', ...T.risks.map(x => el('li', '', x))), el('label', 'tick', agree, T.agree),
      was && !was.answer && el('p', 'note', fill(T.sentAt, { day: day(was.at) }))], was ? T.applyAgain : T.applyDo, async () => {
      await call('/api/me/ask', { twitch: room(box.twitch.value), about: box.about.value, contact: box.contact.value, agree: agree.checked, lang: lang() });
      toast(T.applied);
      await reload();
      scrollTo({ top: 0 });
    }),
    el('div', 'half',
      me.contact && el('section', '', reach(T.askAdmin, me.contact)),
      el('section', '', el('div', 'part', el('h2', '', T.account), el('p', 'note', fill(T.you, me)), btn('small', T.changePass, change)),
        el('div', 'part', el('h2', '', T.email), ...mailPart(reload)),
        el('div', 'part', el('h2', '', T.leave), el('p', 'note', T.leaveNote), btn('small risk', T.leave, async () => {
          if (!await ask(T.askLeave, T.leave, T.cancel, '')) return;
          await call('/api/me/leave', {});
          location.replace('/');
        })),
        el('details', '', el('summary', '', T.kept), kept()))));
}

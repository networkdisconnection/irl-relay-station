// 浮層和「功能」頁共用：把後端給的數字寫成畫面上的字。兩種語言都在這裡，因為浮層不載入整份網站的文字。
const SKY = {                                        // WMO 天氣代碼：[圖示, 繁體, 簡體]。晚上的晴天換成月亮
  0: ['☀️', '晴', '晴'], 1: ['🌤️', '晴時多雲', '晴间多云'], 2: ['⛅', '多雲', '多云'], 3: ['☁️', '陰', '阴'], 45: ['🌫️', '霧', '雾'], 48: ['🌫️', '霧', '雾'],
  51: ['🌦️', '毛毛雨', '毛毛雨'], 53: ['🌦️', '毛毛雨', '毛毛雨'], 55: ['🌧️', '毛毛雨', '毛毛雨'], 56: ['🌧️', '凍雨', '冻雨'], 57: ['🌧️', '凍雨', '冻雨'],
  61: ['🌦️', '小雨', '小雨'], 63: ['🌧️', '雨', '雨'], 65: ['🌧️', '大雨', '大雨'], 66: ['🌧️', '凍雨', '冻雨'], 67: ['🌧️', '凍雨', '冻雨'],
  71: ['🌨️', '小雪', '小雪'], 73: ['🌨️', '雪', '雪'], 75: ['❄️', '大雪', '大雪'], 77: ['🌨️', '雪粒', '雪粒'],
  80: ['🌦️', '陣雨', '阵雨'], 81: ['🌧️', '陣雨', '阵雨'], 82: ['⛈️', '強陣雨', '强阵雨'], 85: ['🌨️', '陣雪', '阵雪'], 86: ['❄️', '強陣雪', '强阵雪'],
  95: ['⛈️', '雷雨', '雷雨'], 96: ['⛈️', '雷雨冰雹', '雷雨冰雹'], 99: ['⛈️', '雷雨冰雹', '雷雨冰雹'] };
const HOURS = { 'Asia/Taipei': 8, 'Asia/Bangkok': 7, 'Asia/Tokyo': 9 };
const WORDS = {
  tw: { days: '日一二三四五六', today: '今天', live: '這一場', km: '公里', mi: '英里', ms: '延遲', open: '直播即將開始', away: '暫時離開，馬上回來', brb: '馬上回來', end: '今天就播到這裡，謝謝收看', gone: '已離開' },
  cn: { days: '日一二三四五六', today: '今天', live: '这一场', km: '公里', mi: '英里', ms: '延迟', open: '直播即将开始', away: '暂时离开，马上回来', brb: '马上回来', end: '今天就播到这里，谢谢观看', gone: '已离开' } };

const CHEER = {                                      // 追隨，和聊天室裡的訂閱、贈送訂閱、小奇點、揪團。用詞照 Twitch 自己的介面
  tw: { follow: '💜 {who} 追隨了！', sub: '🎉 {who} 訂閱了！', subs: '🎉 {who} 已經訂閱 {n} 個月！', gift: '🎁 {who} 送出 {n} 份訂閱！', give: '🎁 {who} 送 {to} 一份訂閱！', bits: '💎 {who} 送出 {n} 小奇點！', raid: '🚀 {who} 帶著 {n} 位觀眾來了！', test: '🎉 這是一則測試通知', who: '匿名觀眾' },
  cn: { follow: '💜 {who} 关注了！', sub: '🎉 {who} 订阅了！', subs: '🎉 {who} 已经订阅 {n} 个月！', gift: '🎁 {who} 送出 {n} 份订阅！', give: '🎁 {who} 送 {to} 一份订阅！', bits: '💎 {who} 送出 {n} Bits！', raid: '🚀 {who} 带着 {n} 位观众来了！', test: '🎉 这是一条测试通知', who: '匿名观众' } };

const two = n => String(n).padStart(2, '0');

/** 一則通知寫成一句話。 */
export function cheer({ kind, who, n, to }, lang) {
  const C = CHEER[lang] || CHEER.tw, v = { who: who || C.who, n: Number(n).toLocaleString('en-US'), to };
  return (C[kind === 'sub' && n > 1 ? 'subs' : to ? 'give' : kind] || '').replace(/\{(\w+)\}/g, (all, k) => v[k]);
}

/** 一項寫成一行字。t 是後端的時間（毫秒）。 */
export function words({ name, opt, data }, lang, t) {
  const W = WORDS[lang] || WORDS.tw;
  if (name === 'weather') {
    const [icon, tw, cn] = SKY[data.code] || ['', '', ''], temp = opt.unit === 'f' ? data.temp * 9 / 5 + 32 : data.temp;
    return `${data.city} ${Math.round(temp)}°${opt.unit === 'f' ? 'F' : 'C'} ${!data.day && data.code < 2 ? '🌙' : icon} ${lang === 'cn' ? cn : tw}`.trim();
  }
  if (name === 'clock') {
    const d = new Date(t + (HOURS[opt.zone] ?? 8) * 3600e3);          // 三個時區都沒有日光節約時間，自己加就好
    return `${d.getUTCMonth() + 1}/${d.getUTCDate()}（${W.days[d.getUTCDay()]}）${two(d.getUTCHours())}:${two(d.getUTCMinutes())}`;
  }
  if (name === 'status') return `↑ ${(data.kbps / 1000).toFixed(1)} Mbps` + (data.rtt == null ? '' : `　${W.ms} ${data.rtt} ms`);
  if (name === 'speed') {
    const k = opt.unit === 'mi' ? 1 / 1.609344 : 1;
    return `${(data.kmh * k).toFixed(data.kmh * k < 10 ? 1 : 0)} ${opt.unit === 'mi' ? 'mph' : 'km/h'}　${W[opt.reset === 'live' ? 'live' : 'today']} ${(data.km * k).toFixed(data.km * k < 100 ? 1 : 0)} ${W[opt.unit]}`;
  }
  if (name === 'text') return data.text;
  if (name === 'alert') return cheer(data, lang);
  return '';
}

/** 整頁的開場、暫離、馬上回來、收播上面的大字。沒有自己填，就用預設的。 */
export const headline = (which, opt, lang) => (opt && opt[which]) || (WORDS[lang] || WORDS.tw)[which];

/** 暫離了多久。 */
export const gone = (secs, lang) => `${(WORDS[lang] || WORDS.tw).gone} ${secs >= 3600 ? `${Math.floor(secs / 3600)}:` : ''}${two(Math.floor(secs % 3600 / 60))}:${two(secs % 60)}`;

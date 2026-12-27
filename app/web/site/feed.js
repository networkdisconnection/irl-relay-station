// 直播狀態的即時更新。平常走 WebSocket，後端每秒送一次；連不上時改成每 5 秒問一次。
import { api } from './dom.js';

const QUIET = 10_000, GRACE = 3_000, WAITS = [1, 2, 4, 8, 15, 30];

/** 手上比 at 還新、那份資料裡又沒有的：後端寫好那份資料、送過來的路上，這幾則先到了，要留著。 */
const late = (had, got, at) => had.filter(x => x.at >= at && !got.some(y => y.at === x.at && y.who === x.who && y.text === x.text));

export class Feed {
  constructor(gone) {
    Object.assign(this, { gone, state: null, build: '', points: [], events: [], lines: [], room: false, skew: 0, heard: 0, tries: 0, asked: 0, grace: 0, ws: null, on: false });
    this.subs = new Set();
    this.back = () => {                              // 手機鎖定一陣子再打開：先給 3 秒連回來，不要馬上說斷線
      if (document.hidden) return;
      this.grace = Date.now() + GRACE;
      if (Date.now() - this.heard > 2000) this.connect();
    };
  }

  start() {
    if (this.on) return;
    this.on = true;
    this.heard = Date.now();
    this.timer = setInterval(() => this.tick(), 1000);
    document.addEventListener('visibilitychange', this.back);
    this.connect();
  }

  stop() {
    this.on = false;
    clearInterval(this.timer);
    clearTimeout(this.later);
    document.removeEventListener('visibilitychange', this.back);
    this.drop();
    this.state = null;
  }

  /** 有新消息時呼叫 fn(消息)；每秒也會呼叫一次 fn(null)，讓「幾秒前」這種字能動。 */
  listen(fn) {
    this.subs.add(fn);
    return () => this.subs.delete(fn);
  }

  /** 後端的時間（秒）。手機的時鐘不準也沒關係。 */
  now() { return Date.now() / 1000 + this.skew; }

  /** 這一頁多久沒收到消息了。0＝正常。 */
  stale() {
    const t = Date.now(), quiet = t - this.heard;
    return this.state && quiet > QUIET && t > this.grace ? Math.round(quiet / 1000) : 0;
  }

  drop() {
    const ws = this.ws;
    this.ws = null;
    if (ws) ws.close();
  }

  connect() {
    if (!this.on) return;
    clearTimeout(this.later);
    this.drop();
    const ws = this.ws = new WebSocket(`wss://${location.host}/ws`);
    this.opened = Date.now();
    ws.onmessage = e => {
      if (this.ws !== ws) return;
      this.tries = 0;
      this.take(JSON.parse(e.data));
    };
    ws.onclose = e => {
      if (this.ws !== ws) return;
      this.ws = null;
      if (e.code === 4001) this.ask();               // 登出或停用：問一次就知道是不是自己
      this.later = setTimeout(() => this.connect(), 1000 * WAITS[Math.min(this.tries++, WAITS.length - 1)] * (.8 + Math.random() * .4));
    };
  }

  tick() {
    const t = Date.now();
    if (this.ws && t - Math.max(this.heard, this.opened) > QUIET) {      // 連著卻沒有消息：當作斷了，重連
      this.tries++;
      this.connect();
    }
    if (this.tries >= 2 && t - this.asked > 5000 && !document.hidden) this.ask();
    this.tell(null);
  }

  async ask() {
    this.asked = Date.now();
    try {
      this.take(await api('/api/me/state'));
    } catch (e) {
      if (e.status === 401 && this.on) this.gone();
    }
  }

  /** 按了按鈕之後，後端直接回傳的新狀態。 */
  put(state) { this.take(state); }

  take(m) {
    if (!this.on) return;
    this.heard = Date.now();
    if (m.build) this.build = m.build;
    if (m.t === 'hello' || m.t === 'state') {
      this.skew = m.at - Date.now() / 1000;
      this.state = m;
    }
    if (m.t === 'hello') Object.assign(this, { points: [...m.points, ...late(this.points, m.points, m.at)], events: m.events, lines: [...m.chat, ...late(this.lines, m.chat, m.at)], room: m.room });
    else if (m.t === 'point') this.points = [...this.points.filter(p => p.at > m.at - 600), m];
    else if (m.t === 'chat') this.lines = [...this.lines, ...m.lines].slice(-100);
    else if (m.t === 'event') {                      // 時間軸由後端合併，所以重問一次
      clearTimeout(this.soon);
      this.soon = setTimeout(() => this.ask(), 500);
    }
    this.tell(m);
  }

  tell(m) { for (const fn of this.subs) fn(m); }
}

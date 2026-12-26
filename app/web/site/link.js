// 浮層和 OBS 控制頁共用：拿一把碼連回中繼站的 WebSocket。斷線後 1 到 30 秒漸進重連。
const WAITS = [1, 2, 4, 8, 15, 30];

// 在 OBS 裡：把這兩頁存一份在電腦裡，開機時還沒有網路也打得開（sw.js）
if (window.obsstudio && navigator.serviceWorker) navigator.serviceWorker.register('/sw.js').catch(() => {});

export class Link {
  /** quiet：這麼久（毫秒）沒消息就當作斷了。heard(消息)、closed(代號)；closed 可以回傳幾秒後再連。 */
  constructor(path, code, quiet, heard, closed) {
    Object.assign(this, { path, code, quiet, heard, closed, ws: null, tries: 0, next: 0, last: 0 });
  }

  /** 每秒叫一次。計時的方式由各頁自己決定，因為 OBS 沒顯示這一頁時，瀏覽器會把計時器放慢。 */
  tick() {
    const t = Date.now();
    if (this.ws && t - this.last > this.quiet) this.drop();
    if (!this.ws && t >= this.next) this.connect();
  }

  send(m) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(m));
  }

  drop(wait = WAITS[Math.min(this.tries, WAITS.length - 1)] * (.8 + Math.random() * .4)) {
    const ws = this.ws;
    this.ws = null;
    this.tries++;
    this.next = Date.now() + wait * 1000;
    if (ws) ws.close();
  }

  connect() {
    const ws = this.ws = new WebSocket(`wss://${location.host}${this.path}`);
    this.last = Date.now();
    ws.onopen = () => ws.send(JSON.stringify({ code: this.code }));
    ws.onmessage = e => {
      if (this.ws !== ws) return;
      this.last = Date.now();
      this.tries = 0;
      this.heard(JSON.parse(e.data));
    };
    ws.onclose = e => { if (this.ws === ws) this.drop(this.closed(e.code)); };
  }
}

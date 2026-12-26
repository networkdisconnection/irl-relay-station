// 測試網站：真的後端和網頁，在 app 的映像裡跑（serve.py）。browser.mjs 和 others.mjs 共用。
import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const NAME = 'irl-web-test';
export const ROOT = fileURLToPath(new URL('../..', import.meta.url)), OUT = join(process.env.CI_OUT || join(ROOT, 'ci-out'), 'shots');
export const LIVE = 'https://live.irl.test', ADMIN = 'https://irl-admin.irl.test', PASS = 'correct horse battery', KEY = 'live_123456789_AbCdEfGhIjKlMnOpQrStUv';      // 假的。gitleaks:allow
export const logs = [], sleep = ms => new Promise(r => setTimeout(r, ms));
mkdirSync(OUT, { recursive: true });

/** 架起來。live 是使用者的網站開在這台的哪個埠。 */
export function serve(live = 8443) {
  const server = spawn('docker', ['run', '--rm', '--name', NAME, '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--tmpfs', '/tmp:mode=1777',
    ...[`${live}:8443`, '8444:8444', '8080:8080'].flatMap(p => ['-p', `127.0.0.1:${p}`]), '-v', `${ROOT}/tests:/tests:ro`, '-v', `${ROOT}/cards:/cards:ro`, 'irl-relay-app:dev', 'python', '-u', '/tests/web/serve.py'], { stdio: ['ignore', 'pipe', 'inherit'] });
  return new Promise((ok, no) => {
    let rest = '';
    server.stdout.setEncoding('utf8').on('data', x => {
      const lines = (rest + x).split('\n');
      rest = lines.pop();
      for (const l of lines) { if (l === 'ready') ok(); else { logs.push(l); console.log(`  後端：${l}`); } }
    });
    server.on('exit', code => no(new Error(`測試網站沒有起來（${code}）`)));
  });
}

export const close = () => execFileSync('docker', ['rm', '-f', NAME], { stdio: 'ignore' });

/** 對假的手機、Twitch、天氣下指令，見 serve.py。 */
export async function stage(what, data = {}) {
  const r = await fetch('http://127.0.0.1:8080/', { method: 'POST', body: JSON.stringify({ do: what, ...data }) });
  assert.equal(r.status, 200, what);
  return r.json();
}

/** 在設定頁選一張手機直著拍的照片：檔案裡存的是橫的，左紅右藍，另外註明要轉 90 度。轉正之後是上紅下藍。 */
export const PHOTO = `() => {
  const c = Object.assign(document.createElement('canvas'), { width: 400, height: 300 }), g = c.getContext('2d');
  for (const [x, color] of [[0, '#f00'], [200, '#00f']]) { g.fillStyle = color; g.fillRect(x, 0, 200, 300); }
  const exif = new Uint8Array([255, 225, 0, 34, 69, 120, 105, 102, 0, 0, 77, 77, 0, 42, 0, 0, 0, 8, 0, 1, 1, 18, 0, 3, 0, 0, 0, 1, 0, 6, 0, 0, 0, 0, 0, 0]);
  c.toBlob(jpg => {
    const box = new DataTransfer(), pick = document.querySelector('input[type=file]');
    box.items.add(new File([jpg.slice(0, 2), exif, jpg.slice(2)], 'photo.jpg', { type: 'image/jpeg' }));
    pick.files = box.files;
    pick.dispatchEvent(new Event('change'));
  }, 'image/jpeg', 1);
}`;

/** 伺服器收到的，要是轉正的那張照片：整張都在，上下空的地方是模糊之後的暗色。 */
export async function photoArrived() {
  const { size, colors } = await stage('pixels', { at: [[540, 600], [540, 1320], [540, 30], [540, 1890]] });
  const far = colors.map((c, i) => Math.max(...c.map((v, k) => Math.abs(v - [[63, 102, 240], [32, 240, 118], [42, 118, 178], [28, 181, 124]][i][k]))));
  assert.deepEqual(size, [1080, 1920]);
  assert.ok(far.every(x => x <= 8), `顏色不對：${JSON.stringify(colors)}`);
}

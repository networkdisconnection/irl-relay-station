"""整合測試共用的工具。整支程式跑在 vps 這個 namespace 裡。先跑 up.sh。"""
import atexit
import base64
import gzip
import hashlib
import hmac
import http.client
import json
import os
import random
import re
import signal
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

if os.stat('/proc/self/ns/net').st_ino != os.stat('/var/run/netns/vps').st_ino:
    os.execvp('nsenter', ['nsenter', '--net=/var/run/netns/vps', sys.executable, '-u', *sys.argv])

RIG = Path(__file__).resolve().parent
ROOT = RIG.parents[1]
WORK = Path(os.environ.get('WORK', '/tmp/irl-rig'))
MEDIA = RIG / 'media'
os.environ.update(DOCKER_HOST=f'unix://{WORK}/docker.sock', DOCKER_CONFIG=f'{WORK}/client', PATH=f"{WORK}/docker:{os.environ['PATH']}")
ROAM = os.environ.get('ROAM') == '1'                          # 每個人都當作連到一半換過連接埠：同樣的測試，全部經過 roam 再跑一遍
APP = '' if os.environ.get('PINNED') == '1' else 'irl-relay-app:dev'      # 空的：用 compose.yml 釘的那一份，ctl 自己會去拿
EXT, ROAD = (['nsenter', f'--net=/var/run/netns/{ns}'] for ns in ('ext', 'road'))
FFMPEG = ['ffmpeg', '-hide_banner', '-loglevel', 'error']
PUBLIC, OUTSIDE = '198.51.100.1', '198.51.100.77'
PASSWORD = 'correct horse battery'
failed, started = [], []


# ── 小工具 ──

def run(*cmd, input=None, **env):
    """執行指令，回傳 (結束碼, 輸出)。10 分鐘還沒做完，就當作卡住了。"""
    r = subprocess.run([str(c) for c in cmd], cwd=ROOT, input=input, capture_output=True, text=not isinstance(input, bytes), env={**os.environ, **env}, timeout=600)
    out = r.stdout + r.stderr
    return r.returncode, (out if isinstance(out, str) else out.decode(errors='replace')).strip()


def spawn(*cmd, ns=EXT, **pipes):
    """在背景跑，預設在外面的網路。錯誤訊息寫進 phones.log。"""
    with open(WORK / 'phones.log', 'ab') as log:
        p = subprocess.Popen([str(c) for c in (*ns, *cmd)], start_new_session=True, **{'stdin': subprocess.DEVNULL, 'stdout': subprocess.DEVNULL, 'stderr': log, **pipes})
    started.append(p)
    return p


@atexit.register
def sweep():
    """測試做到一半壞掉，也要收乾淨。"""
    for p in started:
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()


def ctl(*args, force=True, input=None):
    return run('./ctl', *args, input=input, **({'FORCE': '1'} if force else {}))


def must(result):
    if result[0]:
        raise SystemExit(f'指令失敗（{result[0]}）：{result[1][-2000:]}')
    return result[1]


def check(name, ok, info=''):
    print('  ', '✓' if ok else '✗', name, info, flush=True)
    if not ok:
        failed.append(name)


def section(name):
    print(f'── {name}', flush=True)


def done():
    if ROAM:
        who = re.findall(r'\[SRT\] \[conn ([\d.]+):\d+\] opened', run('docker', 'compose', 'exec', '-T', 'mediamtx', 'cat', '/logs/mediamtx.log')[1])
        via = who.count(address('roam'))
        check('真的都經過 roam', via > 0 and not [x for x in who if x.startswith('198.51.100.')], f'{via} 條，直接連的 {[x for x in who if x.startswith("198.51.100.")]}')
    print('全部通過' if not failed else f'沒過 {len(failed)} 項：{failed}', flush=True)
    sys.exit(bool(failed))


def wait(test, seconds=40):
    """等到 test() 成立，回傳等了幾秒；沒等到就回傳 None。"""
    t = time.time()
    while time.time() - t < seconds:
        try:
            if test():
                return round(time.time() - t, 1)
        except (OSError, ValueError, KeyError, IndexError, http.client.HTTPException):
            pass
        time.sleep(.15)
    return None


def setting(**values):
    """改 .env。"""
    f = ROOT / '.env'
    lines = (f if f.exists() else ROOT / '.env.example').read_text().splitlines()
    for k, v in values.items():
        lines = [x for x in lines if not x.startswith(k + '=')] + [f'{k}={v}']
    f.write_text('\n'.join(lines) + '\n')


def install(lost=25):
    """填好設定，把中繼站裝起來。Twitch 換成替身，等待的時間縮短。lost：手機或 OBS 不見幾秒，就自動下播。正式環境最短是 300。"""
    (ROOT / 'compose.override.yml').write_text(f'''\
# 測試用，不會進 git
services:
  out:
    environment: {{SSL_CERT_FILE: /rig/twitch.crt, INGEST: "rtmps://ingest.irl.test/app"}}
    volumes: ["{WORK}/twitch.crt:/rig/twitch.crt:ro"]
  app:
    environment: {{INGEST: "rtmps://ingest.irl.test/app", STOP_S: "8", LOST_S: "{lost}"}}
''')
    _, public = run('sh', '-c', f'[ -s {WORK}/age.key ] || age-keygen -o {WORK}/age.key 2>/dev/null; age-keygen -y {WORK}/age.key')
    setting(COMPOSE_PROFILES='', LIVE_HOST='live.irl.test', ADMIN_HOST='irl-admin.irl.test', NODE_HOST='hk1.irl.test', IN_SUFFIX='in.irl.test',
            WAN_IF='pub0', PROD_MTX='prod-mediamtx', AGE_RECIPIENT=public, APP_IMAGE=APP)


def running(lost=25):
    """每個測試檔都可以單獨跑：還沒裝就先裝。前一個沒跑完的話，刪掉它留下來的使用者，最多只能有 3 位。"""
    if run('docker', 'compose', 'ps', '-q', 'app')[1] == '' or not (ROOT / '.env').exists():
        install(lost)
        must(ctl('init'))
        must(ctl('up'))
    elif f'LOST_S: "{lost}"' not in (ROOT / 'compose.override.yml').read_text():
        install(lost)
        must(ctl('up'))
    code = 'import json,sqlite3; print(json.dumps(sqlite3.connect("/db/core.db").execute("SELECT id,state FROM users").fetchall()))'
    for uid, state in json.loads(must(run('docker', 'compose', 'exec', '-T', 'app', 'python', '-c', code))):
        if state != 'disabled':
            admin('disable', who=uid)
        admin('delete', who=uid)
    if ROAM:                                                  # 防火牆重新載入會清空，所以一直補
        who = ', '.join(f'198.51.100.{n} . 8891 timeout 1h' for n in range(2, 255))
        spawn('sh', '-c', f'while :; do nft add element inet irl_relay moved "{{ {who} }}" 2>/dev/null; sleep .5; done', ns=())
        time.sleep(4)


# ── 看狀態 ──

def fetch(host, port, path, **headers):
    c = http.client.HTTPConnection(host, port, timeout=5)
    c.request('GET', path, headers=headers)
    r = c.getresponse()
    return json.loads(r.read()) if r.status == 200 else {}


def address(service):
    return must(run('docker', 'inspect', '-f', '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}', f'irl-relay-{service}-1'))


def relay(path):
    """中繼站的 MediaMTX。"""
    key = base64.b64decode((ROOT / 'secrets/dash.key').read_text())
    word = hmac.new(key, b'api', hashlib.sha256).hexdigest()
    return fetch(address('mediamtx'), 9997, path, Authorization='Basic ' + base64.b64encode(f'api:{word}'.encode()).decode())


def owner():
    """站長自己正式直播的那條連線。"""
    return next(c for c in fetch('127.0.0.1', 9997, '/v3/srt/conns/list')['items'] if c['path'] == 'irl' and c['state'] == 'publish')


def unfilled(x):
    """這條連線還缺幾個封包：缺過的，扣掉重送之後補上的。"""
    return x['packetsReceivedLoss'] - x['packetsReceivedRetrans'] + x['packetsReceivedDrop']


def twitch(key):
    """Twitch 收到的連線。"""
    out = json.loads(run(*EXT, 'curl', '-s', 'http://127.0.0.1:9995/v3/rtmps/conns/list')[1])
    return [c for c in out['items'] if c['path'] == 'app/' + key and c['state'] == 'publish']


def goodbye(key, which=-1):
    """送到 Twitch 的那一條連線（預設看最後一條）是怎麼結束的。stream unpublished＝有正式說結束；其他的，Twitch 會當成斷線，再等 90 秒。"""
    log = (WORK / 'ext.log').read_text(errors='replace')
    who = re.findall(rf"\[conn (\S+)\] is publishing to path 'app/{re.escape(key)}'", log)[which]
    return re.findall(rf'\[conn {re.escape(who)}\] closed: (.*)', log)[-1]


def flaws(user):
    """下播之後，把觀眾收到的從頭解一遍，回傳 (幾個檔案, 解不開的地方)。還在播的時候不能看：錄影的最後一格可能只寫了一半，會被當成壞掉。"""
    if wait(lambda: not user.on_twitch(), 15) is None:
        raise SystemExit('還沒下播，錄影還沒寫完')
    time.sleep(1)
    files = sorted((WORK / 'twitch/app' / user.key).glob('*.ts'))
    out = []
    for i, file in enumerate(files, 1):
        bad = broken(file)
        out += [f'第 {i} 個檔案，{"?" if t is None else t} 秒：{what}' for t, what in bad]
        if bad and (keep := os.environ.get('CI_OUT')):        # 壞掉的前後幾秒跟結果一起留下來。跟原本的影片比，就知道少了哪幾個封包
            t = bad[0][0]
            run(*FFMPEG, '-y', *(('-t', 60) if t is None else ('-ss', max(0, t - 3), '-t', 6)), '-i', file, '-c', 'copy', f'{keep}/broken-{file.stem}.ts')
    return len(files), out


def broken(file):
    """這個檔案解不開的地方：[(第幾秒, 錯誤)]。整格都解不開的，不知道是第幾秒，寫 None。

    換畫面之前的最後一格不算：連線斷在一格的中間時，MediaMTX 會把收到的那半格照樣送出去（docs/decisions.md）。
    """
    def said(text): return [f'{a} {b}' for a, b in re.findall(r'^\[(h264|aac) @ \w+\] (.*)', text, re.M)]
    bad = Counter(said(run('ffmpeg', '-hide_banner', '-loglevel', 'error', '-i', file, '-f', 'null', '-')[1]))
    if not bad:
        return []
    frames = json.loads(subprocess.run(['ffprobe', '-v', 'quiet', '-threads', '1', '-show_frames', '-show_log', '16', '-show_entries',   # 逐格看比較慢，有錯才看
        'frame=media_type,pts_time,key_frame:log=message', '-of', 'json', file], capture_output=True, text=True).stdout)['frames']
    video = [x for x in frames if x['media_type'] == 'video']
    last, at = {id(a) for a, b in zip(video, video[1:]) if b['key_frame']}, {}
    for x in frames:
        for what in said('\n'.join(y['message'] for y in x.get('logs', ()))):
            if id(x) in last:
                bad[what] -= 1
            else:
                at[what] = float(x.get('pts_time', 0))
    return [(at.get(what), what) for what in bad.elements()]


def holes(key):
    """觀眾到現在為止收到的，中間少了幾格（每秒 30 格）。最後兩秒可能還沒有寫完，不算。"""
    file = sorted((WORK / 'twitch/app' / key).glob('*.ts'))[-1]
    text = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v', '-show_entries', 'packet=pts_time', '-of', 'csv=p=0', file], capture_output=True, text=True).stdout
    t = sorted(float(x) for x in re.findall(r'\d+\.\d+', text))
    t = [x for x in t if x < t[-1] - 2]
    return sum(round((b - a) * 30) - 1 for a, b in zip(t, t[1:]))


def average(file, *where, how=()):
    """最後一格的畫面，平均是什麼顏色：(Y, U, V)。"""
    raw = subprocess.run([*FFMPEG, *where, '-i', file, *how, '-vf', 'scale=16:16', '-pix_fmt', 'yuv420p', '-f', 'rawvideo', '-'], capture_output=True).stdout[-384:]
    return tuple(round(sum(x) / 64 / n) for x, n in ((raw[:256], 4), (raw[256:320], 1), (raw[320:], 1)))


def seen(key):
    """觀眾現在看到的畫面，平均是什麼顏色。"""
    return average(sorted((WORK / 'twitch/app' / key).glob('*.ts'))[-1], '-sseof', '-5')


def offsets(file):
    """白畫面和嗶聲的時間差，毫秒，正數是聲音晚。"""
    return [ms for _, ms in flashes(file) if ms is not None]


def flashes(file):
    """每次閃白：(第幾秒, 嗶聲晚了幾毫秒)。前後半秒都沒有嗶聲的話，第二個是 None。"""
    def probe(*args):
        return subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-copyts', '-i', file, *args, '-f', 'null', '-'], capture_output=True, text=True).stdout

    def starts(text, value, loud):
        """超過 loud 的每一次，從什麼時候開始。安靜 0.1 秒以上才算新的一次，不能只比前後兩格（docs/decisions.md「聽嗶聲」）。"""
        t = [float(x) for x in re.findall(r'pts_time:([\d.]+)', text)]
        v = [-200.0 if 'inf' in x else float(x) for x in re.findall(value, text)]
        up = [a for a, b in zip(t, v) if b > loud]
        return [b for a, b in zip(t[:1] + up, up) if b - a > .1]
    flash = starts(probe('-an', '-vf', 'signalstats,metadata=print:key=lavfi.signalstats.YAVG:file=-'), r'YAVG=([\d.]+)', 150)
    beep = starts(probe('-vn', '-ac', '1', '-ar', '48000', '-af', 'asetnsamples=48,astats=metadata=1:reset=1,ametadata=print:key=lavfi.astats.Overall.Peak_level:file=-'),
                  r'Peak_level=(-?[\w.]+)', -20)
    near = [[(b - f) * 1000 for b in beep if abs(b - f) < .5] for f in flash]
    return [(f, round(min(x, key=abs)) if x else None) for f, x in zip(flash, near, strict=True)]


def firewall():
    """正式環境的防火牆，不含計數器。"""
    return re.sub(r'packets \d+ bytes \d+', '', ''.join(run('nft', 'list', 'table', *t)[1] for t in (('inet', 'host_firewall'), ('inet', 'ssh_allowlist'), ('ip', 'irl_standby'))))


def admin(path, **data):
    """站長在管理頁做的事。"""
    code = 'import asyncio,json,sys; from relay.__main__ import call; p,d=json.load(sys.stdin); print(json.dumps(asyncio.run(call(p,**d))))'
    return json.loads(must(run('docker', 'compose', 'exec', '-T', 'app', 'python', '-c', code, input=json.dumps([path, data]))))


def used(service):
    """這個容器用掉幾秒的 CPU、因為到了上限被擋住幾秒。"""
    rows = dict(x.split() for x in must(run('docker', 'compose', 'exec', '-T', service, 'cat', '/sys/fs/cgroup/cpu.stat')).splitlines())
    return int(rows['usage_usec']) / 1e6, int(rows.get('throttled_usec', 0)) / 1e6


def limit(service):
    """這個容器最多可以用幾核。看真正套用的，不用跟 compose.yml 各寫一份。"""
    most, period = must(run('docker', 'compose', 'exec', '-T', service, 'cat', '/sys/fs/cgroup/cpu.max')).split()
    return int(most) / int(period)


# ── 在外面走動的手機 ──

def net(ns, *cmd):
    return must(run('nsenter', f'--net=/var/run/netns/{ns}', *cmd))


def road(*nets):
    """手機自己的 namespace（road）。nets：每張網卡（eth0、eth1…）用得到的位址，另一頭是 ext 的 road0、road1…
    ext 幫它回應 ARP，所以 VPS 看到的是手機自己的 IP。那一頭也要有位址：不然 ext 用 lo 的 1.1.1.1 去問手機在哪裡，手機不理它，線路每 48 秒就斷一次。"""
    run('ip', 'netns', 'del', 'road')
    for i, _ in enumerate(nets):
        run('nsenter', '--net=/var/run/netns/ext', 'ip', 'link', 'del', f'road{i}')      # 上一個測試沒跑完會留著。只刪 road 的話，核心要過一下才收掉，名稱會撞到
    must(run('ip', 'netns', 'add', 'road'))
    net('road', 'ip', 'link', 'set', 'lo', 'up')
    net('ext', 'sysctl', '-qw', 'net.ipv4.ip_forward=1', 'net.ipv4.conf.eth0.proxy_arp=1')
    for i, ips in enumerate(nets):
        must(run('ip', 'link', 'add', f'road{i}', 'netns', 'ext', 'type', 'veth', 'peer', 'name', f'eth{i}', 'netns', 'road'))
        net('ext', 'ip', 'addr', 'add', f'{OUTSIDE}/32', 'dev', f'road{i}')
        net('ext', 'ip', 'link', 'set', f'road{i}', 'up')
        net('ext', 'sysctl', '-qw', f'net.ipv4.conf.road{i}.proxy_arp=1')
        net('ext', 'ip', 'route', 'add', ips, 'dev', f'road{i}')
        net('road', 'ip', 'link', 'set', f'eth{i}', 'up')


def quality(up='', down='', which=0):
    """線路的品質（tc netem 的寫法），空的就是正常。which：手機的第幾張網卡。"""
    for ns, dev, how in ('road', f'eth{which}', up), ('ext', f'road{which}', down):
        run('nsenter', f'--net=/var/run/netns/{ns}', 'tc', 'qdisc', 'del', 'dev', dev, 'root')
        if how:
            net(ns, 'tc', 'qdisc', 'add', 'dev', dev, 'root', 'netem', *how.split())


def start(f, ns=ROAD, **where):
    """會自己重連的手機，緩衝跟 Moblin 一樣是 3 秒。where：推流網址要改的地方，見 User.srt。"""
    return spawn('bash', '-c', 'while :; do "$@"; sleep 1; done', '_', *FFMPEG, '-re', '-stream_loop', '-1', '-i', MEDIA / 'big.ts', '-c', 'copy', '-f', 'mpegts', f.srt(latency=3000, **where), ns=ns)


def detail(f, where='live'):
    """手機那條連線現在的數字，prog 是 OBS 送回來的那條。沒有連線的話是空的。"""
    return next((c for c in relay('/v3/srt/conns/list')['items'] if c['path'] == f'{where}/{f.code}' and c['state'] == 'publish'), {})


def numbers(x):
    return '，'.join(f"{name} {x.get(key, 0):.0f}" for name, key in (('收到', 'packetsReceived'), ('缺過', 'packetsReceivedLoss'), ('重送的', 'packetsReceivedRetrans'),
                                                                     ('其中重複或太晚的', 'packetsReceivedDrop'), ('延遲（毫秒）', 'msRTT')))


def frames(f, seconds):
    """觀眾最後這幾秒收到的畫面：(幾格, 兩格之間最多隔幾毫秒)。少一格的話，每秒 30 格的會隔 67 毫秒，60 格的會隔 33 毫秒。"""
    file = max((WORK / 'twitch/app' / f.key).glob('*.ts'), key=lambda p: p.stat().st_mtime)
    out = run('ffprobe', '-v', 'quiet', '-select_streams', 'v', '-show_entries', 'packet=pts_time', '-of', 'csv=p=0', file)[1]
    at = sorted(float(x) for x in re.findall(r'^\d[\d.]*', out, re.M))
    at = [x for x in at if x > at[-1] - seconds]
    return len(at), round(max(b - a for a, b in zip(at, at[1:])) * 1000)


def router(who=''):
    """外面變成一台家裡的路由器：用核心真的 NAT，連接埠亂選。who：誰要經過它，nft 的寫法。空的就是拿掉。"""
    run(*EXT, 'nft', 'destroy', 'table', 'ip', 'router')
    if who:                                                   # back：送到舊的連接埠的，真的路由器不會說什麼，就是不見了
        net('ext', 'nft', f'''table ip router {{
            chain out {{ type nat hook postrouting priority srcnat; {who} udp dport 8891 masquerade to :20000-60000 random; }}
            chain back {{ type filter hook input priority filter; udp sport 8891 ct state new drop; }}
        }}''')


def swap():
    """路由器忘了現在的連線：下一個封包就從另一個連接埠出去。有的路由器、寬頻業者、加速器，直播到一半會這樣。"""
    must(run(*EXT, 'python3', '-I', '-c', '''
import socket, struct
s = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 12)              # NETLINK_NETFILTER
s.send(struct.pack('=IHHII', 20, 1 << 8 | 2, 5, 1, 0) + struct.pack('=BBH', socket.AF_INET, 0, 0))      # ctnetlink 的「全部刪掉」
raise SystemExit(-struct.unpack('=i', s.recv(99)[16:20])[0])'''))


def smooth(f, seconds, each=lambda: None):
    """這幾秒，觀眾是不是每一格都收到，而且從頭到尾是同一條連線。each：這段時間裡一直做的事。回傳 (是不是, 說明)。"""
    c, line = f.conn(), f.on_twitch()
    card = wait(lambda: each() or not f.online('out'), seconds)
    count, gap = frames(f, seconds)
    return card is None and len(c) == 1 and f.conn() == c and f.on_twitch() == line and gap < 60, f'{count} 格，最多隔 {gap} 毫秒；{numbers(detail(f))}'


def card_seen(f, seconds):
    """接下來這幾秒，觀眾有沒有看到離線卡。"""
    return wait(lambda: not f.online('out'), seconds) is not None


# ── 使用者 ──

class User:
    """一位使用者：接受邀請、設好金鑰、加一支手機。"""

    def __init__(self, tried=True, obs=False):
        nick = f't{random.randrange(1 << 24):06x}'
        r = admin('invite', nick=nick)
        if 'who' not in r:
            raise SystemExit(f'邀請不了：{r}')
        self.uid, self.cookie, self.csrf = r['who'], '', ''
        self.post('/api/accept', code=r['link'].split('#')[1], login=nick, password=PASSWORD, agree=True)
        self.csrf = self.get('/api/me')['csrf']
        self.key = f'live_{random.randrange(10 ** 9)}_{nick}'
        self.post('/api/me/target', key=self.key)
        d = self.post('/api/me/device', label='測試手機')
        self.setup, srt = d, d['srt']
        self.streamid, self.phrase = srt['streamid'], srt['passphrase']
        _, path, self.device, self.secret = self.streamid.split(':')
        self.code = path.split('/')[1]
        if obs:
            self.post('/api/me/settings', mode='obs')
        if tried:
            self.sql('UPDATE channels SET tried=1 WHERE user_id=?')

    def sql(self, statement):
        """跳過試播。只有測試會這樣做。"""
        code = f'import sqlite3; c=sqlite3.connect("/db/core.db",timeout=10); c.execute("{statement}",({self.uid},)); c.commit()'
        must(run('docker', 'compose', 'exec', '-T', 'app', 'python', '-c', code))

    def call(self, method, path, data=None):
        c = http.client.HTTPConnection(address('app'), 8000, timeout=90)
        c.request(method, path, data if data is None or isinstance(data, bytes) else json.dumps(data), {
            'Host': 'live.irl.test', 'Origin': 'https://live.irl.test', 'Content-Type': 'application/json', 'X-CSRF': self.csrf, 'Cookie': '__Host-sid=' + self.cookie})
        r = c.getresponse()
        cookie = r.getheader('Set-Cookie') or ''
        if cookie:
            self.cookie = cookie.split('=', 1)[1].split(';')[0]
        return r.status, json.loads(r.read())

    def get(self, path):
        return self.call('GET', path)[1]

    def post(self, path, **data):
        status, r = self.call('POST', path, data)
        if status != 200:
            raise ValueError(f'{path}：{status} {r}')
        return r

    def picture(self, shape, *color):
        """把「馬上回來」換成自己的圖片，整張同一個顏色 (Y, U, V)。沒說顏色，就是最難壓的雜訊。回傳 HTTP 狀態碼。"""
        n = 1920 * 1080 // 4
        data = gzip.compress(b''.join(bytes([c]) * k for c, k in zip(color, (n * 4, n, n), strict=True))) if color else os.urandom(n * 6)
        return self.call('POST', f'/api/me/card?shape={shape}', data)[0]

    def do(self, what):
        return self.post('/api/me/live', do=what)

    def state(self):
        return self.get('/api/me/state')['state']

    def online(self, where):
        return bool(relay(f'/v3/paths/get/{where}/{self.code}').get('online'))

    def conn(self, where='live'):
        """手機的那條連線。where='prog'：電腦的 OBS 送回來的那條。"""
        return [c['id'] for c in relay('/v3/srt/conns/list')['items'] if c['path'] == f'{where}/{self.code}' and c['state'] == 'publish']

    def on_twitch(self):
        return [c['id'] for c in twitch(self.key)]

    def srt(self, latency=500, at=f'{PUBLIC}:8891', **change):
        """推流網址。latency 是緩衝，毫秒。其他的可以故意換掉其中一樣。"""
        p = {'streamid': self.streamid, 'passphrase': self.phrase, **change}
        return f'srt://{at}?' + '&'.join(f'{k}={v}' for k, v in p.items() if v) + f'&pkt_size=1316&latency={latency * 1000}'

    def phone(self, file='stereo.ts', codec=('-c', 'copy'), **change):
        """手機開始推流。聲音一格包一包，跟真的 App 一樣，不然 ffmpeg 會 17 格包一包（docs/decisions.md「聽嗶聲」）。"""
        return spawn(*FFMPEG, '-re', '-stream_loop', '-1', '-i', MEDIA / file, *codec, '-muxdelay', '0', '-muxpreload', '0', '-f', 'mpegts', self.srt(**change))

    def leave(self):
        """測完就刪掉：最多只能有 3 位。"""
        admin('disable', who=self.uid)
        admin('delete', who=self.uid)


def lost(phone):
    """斷訊：不會送出結束的封包。"""
    phone.send_signal(signal.SIGKILL)
    phone.wait()


def stop(phone):
    """在 App 按停止。"""
    phone.send_signal(signal.SIGTERM)
    phone.wait()

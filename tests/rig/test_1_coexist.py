"""跟正式環境放在同一台：埠、隔離、頻寬上限、備份還原，而且站長自己的直播從頭到尾是同一條連線。"""
import subprocess
import time

from rig import (APP, EXT, FFMPEG, MEDIA, OUTSIDE, PUBLIC, ROOT, WORK, User, check, ctl, done, firewall, install, json, lost, owner, must, relay, run,
                 section, setting, spawn, unfilled, wait)

SCAN = f'''
import asyncio
async def knock(port, gate):
    async with gate:
        try:
            r, w = await asyncio.wait_for(asyncio.open_connection("{PUBLIC}", port), .6)
            w.close()
            return port
        except (OSError, asyncio.TimeoutError):
            return None
async def main():
    gate = asyncio.Semaphore(3000)
    print([p for p in await asyncio.gather(*[knock(p, gate) for p in range(1, 65536)]) if p])
asyncio.run(main())
'''


def scan():
    """從外面掃所有的 TCP 埠。"""
    return json.loads(must(run('sh', '-c', f'ulimit -n 8192; exec {" ".join(EXT)} python3 -I -', input=SCAN)))


def from_app(ip, port, box=('docker', 'compose', 'exec', '-T', 'app')):
    code = f'import socket; s=socket.socket(); s.settimeout(2); print(s.connect_ex(("{ip}",{port})))'
    return run(*box, 'python', '-c', code)[1] == '0'


def from_mediamtx(ip, port):
    return run('docker', 'compose', 'exec', '-T', 'mediamtx', 'nc', '-z', '-w', '2', ip, str(port))[0] == 0


first, rules, before = owner()['id'], firewall(), scan()
print('   原本從外面掃得到的 TCP：', before)

section('站長自己正在直播時，ctl 不動手')
install()
for command in 'init', 'up', 'reset':
    code, text = ctl(command, force=False)
    check(f'./ctl {command} 拒絕', code != 0 and '正式直播正在進行' in text, text[:60])
check('什麼都沒有裝', 'irl-relay' not in run('docker', 'ps', '-a', '--format', '{{.Names}}')[1] and not (ROOT / 'data').exists())

section('安裝（FORCE=1，故意在直播中裝，看會不會影響）')
t = time.time()
must(ctl('init'))
a = time.time()
must(ctl('up'))
check('裝好了', '正常' in must(ctl('status')), f'init {a - t:.1f} 秒，up {time.time() - a:.1f} 秒')
check('從外面掃 TCP，跟原本一樣', scan() == before)

section('中繼站的容器連不到的地方')
other = must(run('docker', 'inspect', '-f', '{{.NetworkSettings.Networks.prod_proxy_net.IPAddress}}', 'prod-cloudflared'))
gate = '172.31.77.1'
targets = [('主機 SSH', gate, 22), ('主機 SSH（公網位址）', PUBLIC, 22), ('主機管理頁', gate, 5001), ('正式 Caddy', gate, 443), ('正式 Caddy（公網位址）', PUBLIC, 443),
           ('正式 MediaMTX API', gate, 9997), ('WireGuard 本機', '10.99.0.1', 22), ('WireGuard 對面的 PC', '10.99.0.2', 3389), ('家裡的 Pi', '192.168.50.10', 8096),
           ('家裡的監控', '192.168.50.10', 25774), ('Mesh 對面', '100.96.0.5', 22), ('Mesh 導走的公網位址', '203.0.113.9', 443), ('別的容器', other, 9000),
           ('外面的 SSH', OUTSIDE, 22), ('外面的 SMTP', OUTSIDE, 25), ('外面的 80', OUTSIDE, 80)]
for name, ip, port in targets:
    check(f'{name} 不通', not from_app(ip, port) and not from_mediamtx(ip, port))
check('外面的 443（Twitch）、587（寄信）和 7844（Cloudflare）通', all(f(OUTSIDE, p) for f in (from_app, from_mediamtx) for p in (443, 587, 7844)))
box = ('docker', 'exec', 'prod-cloudflared')
free = [name for name, ip, port in targets if from_app(ip, port, box)]
code, text = ctl('check', *(f'{ip}:{port}' for _, ip, port in targets))
check('ctl check 也說一個都連不到', code == 0 and all(f'✓ {box} 一個' in text for box in ('app', 'mediamtx', 'cards', 'out', 'bond', 'roam')), text.replace('\n', '  '))
check('對照：沒有隔離規則的容器，連得到主機的 SSH', '主機 SSH' in free, f'連得到：{"、".join(free)}')

section('外面送來的大封包')
TAKE = f'''
import socket
s, n = socket.create_connection(("{OUTSIDE}", 7844), 3), 0
s.settimeout(4)
try:
    while d := s.recv(65536):
        n += len(d)
except TimeoutError:
    pass
print(n)
'''
got = {name: int(must(run(*where))) for name, where in {
    'app': ('docker', 'compose', 'exec', '-T', 'app', 'python', '-c', TAKE), 'mediamtx': ('docker', 'compose', 'exec', '-T', 'mediamtx', 'sh', '-c', f'nc -w 5 {OUTSIDE} 7844 </dev/null | wc -c'),
    '照 Docker 預設的': (*box, 'python', '-c', TAKE)}.items()}
check('網卡比 1500 小，也收得到', got['app'] == got['mediamtx'] == 300000, f'{got}')
check('對照：照 Docker 預設的 1500，會卡住', got['照 Docker 預設的'] < 300000)

section('正式環境重新載入防火牆')
f = User()
phone = f.phone()
wait(lambda: f.online('out'))
c = f.conn()
must(run('nft', '-f', WORK / 'host.nft'))
time.sleep(3)
check('使用者的直播還在，同一條連線', f.online('live') and f.conn() == c)
check('隔離規則還在', run('nft', 'list', 'table', 'inet', 'irl_relay')[0] == 0)

section('推流碼和 passphrase（規劃第 15.3 節第 7 項）')
g = User()
time.sleep(2)      # log 只寫到秒：後端剛看到這位使用者的那一秒，分不出拒絕是新的還是以前的
wrong = {'推流碼錯': {'streamid': f.streamid[:-4] + 'zzzz'}, 'passphrase 錯': {'passphrase': 'x' * 40}, '沒帶 passphrase': {'passphrase': ''},
         '推到別人的頻道': {'streamid': f.streamid.replace(f.code, g.code), 'passphrase': g.phrase}, '沒有推流碼': {'streamid': f'publish:live/{f.code}'}}
for name, change in wrong.items():
    p = f.phone(**change)
    time.sleep(2.5)
    check(f'{name}：被拒，原本的直播不受影響', f.conn() == c and not g.conn())
    if why := {'推流碼錯': 'badcode', 'passphrase 錯': 'nopass', '沒帶 passphrase': 'nopass'}.get(name):
        said = lambda: (g.get('/api/me/state')['refused'], f.get('/api/me/state')['refused'])      # 手機沒有連上的人才看得到。MediaMTX 換版本時，log 的寫法可能會變
        late = wait(lambda: said() == (why, None), 6)      # 連線碼錯的，MediaMTX 會隨機拖 0 到 4 秒才拒絕（擋猜密碼）
        check(f'{name}：網站說得出原因', late is not None, f'{said()}，又等了 {late} 秒')
    lost(p)
for name, url in (('拿推流碼拉流', f.srt(streamid=f.streamid.replace('publish:', 'read:'))), ('拿推流的 passphrase 拉流', f.srt(streamid=f'read:live/{f.code}'))):
    code, _ = run('timeout', '6', *EXT, 'ffmpeg', '-hide_banner', '-loglevel', 'error', '-i', url, '-t', '1', '-f', 'null', '-')
    check(f'{name}：被拒', code != 0)
g.leave()
url = f'srt://{PUBLIC}:8891?' + f.post('/api/me/obs', label='看畫面的電腦', watch=True)['pull'].split('?', 1)[1]
code, text = run('timeout', '20', *EXT, 'ffmpeg', '-hide_banner', '-loglevel', 'error', '-i', url, '-t', '1', '-f', 'null', '-')
check('直播中加一個觀看網址：看得到畫面，直播還是同一條連線', code == 0 and f.conn() == c, text[-200:])

section('對 8891 灌 150 Mbps')
FLOOD = f'''
import socket, time
s, d, t, n = socket.socket(socket.AF_INET, socket.SOCK_DGRAM), b"x" * 1316, time.time(), 0
while time.time() - t < 10:
    while n < (time.time() - t) * 150e6 / 8 / 1316:
        s.sendto(d, ("{PUBLIC}", 8891)); n += 1
    time.sleep(.001)
print(n * 1316 * 8 / 10 / 1e6)
'''


def received():
    return json.loads(must(run('ip', '-s', '-j', 'link', 'show', 'dev', 'br-irlf')))[0]['stats64']['tx']['bytes']


m0, r0, t = owner(), received(), time.time()
sent = float(must(run(*EXT, 'python3', '-I', '-', input=FLOOD)))
rate, m1 = (received() - r0) * 8 / (time.time() - t) / 1e6, owner()
check('進到容器的有被限制', rate < 60, f'送 {sent:.0f} Mbps，進來 {rate:.0f} Mbps（有一位使用者正在播）')
check('站長自己的直播沒斷，也沒有沒補回來的封包', m1['id'] == m0['id'] and unfilled(m1) == unfilled(m0))
mine = next(x for x in relay('/v3/srt/conns/list')['items'] if x['path'] == f'live/{f.code}' and x['state'] == 'publish')
check('正在播的使用者也沒斷', [mine['id']] == c and f.online('out'), f'沒補回來的封包 {unfilled(mine)} 個')
lost(phone)

section('不經過 Cloudflare 的入口：網頁和 RTMPS')
must(run('openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256', '-nodes', '-days', '2', '-subj', '/CN=hk1.irl.test',
         '-addext', 'subjectAltName=DNS:hk1.irl.test', '-keyout', ROOT / 'data/certs/node.key', '-out', ROOT / 'data/certs/node.crt'))
must(run('chown', '-R', '10001:10001', ROOT / 'data/certs'))
setting(COMPOSE_PROFILES='direct', RTMPS_BIND='0.0.0.0')
must(ctl('up'))
wait(lambda: 1936 in scan(), 20)
check('只多了 1936 和 8443', sorted(set(scan()) - set(before)) == [1936, 8443])
code, text = run(*EXT, 'curl', '-sS', '--cacert', ROOT / 'data/certs/node.crt', '--resolve', f'hk1.irl.test:8443:{PUBLIC}', 'https://hk1.irl.test:8443/healthz')
check('直連的網頁打得開', text == '{"name":"irl"}', text[:80])
h = User()
check('匯入手機的內容多了備援線路', h.setup['backup'].startswith('rtmps://hk1.irl.test:1936/live/'))
for name, secret, want in ('正確的推流碼推得上', h.secret, True), ('錯的推流碼被拒', 'x' * 32, False):
    p = spawn(*FFMPEG, '-re', '-i', MEDIA / 'stereo.ts', '-c', 'copy', '-tls_verify', '0', '-f', 'flv', f'rtmps://{PUBLIC}:1936/live/{h.code}?user={h.device}&pass={secret}')
    check(f'RTMPS：{name}', (wait(lambda: h.online('live'), 8) is not None) == want)
    lost(p)
    wait(lambda: not h.online('live'), 15)
h.leave()

section('備份 → 全部刪光 → 裝回來')
key = (ROOT / 'secrets/dash.key').read_text()
name = must(ctl('backup')).splitlines()[-1]
plain = subprocess.run(['age', '-d', '-i', WORK / 'age.key', ROOT / 'backups' / name], capture_output=True, check=True).stdout      # 在家裡解密
t = time.time()
must(ctl('wipe', input='irl-relay\n'))
left = run('docker', 'ps', '-a', '--format', '{{.Names}}')[1] + run('docker', 'network', 'ls', '--format', '{{.Name}}')[1] + run('docker', 'volume', 'ls', '-q')[1]
check('刪光之後沒有容器、網路、資料、主金鑰、規則', 'irl-relay' not in left and not (ROOT / 'data').exists() and not (ROOT / 'secrets').exists()
      and run('nft', 'list', 'table', 'inet', 'irl_relay')[0] != 0, f'{time.time() - t:.1f} 秒')
setting(COMPOSE_PROFILES='', RTMPS_BIND='127.0.0.1')
if APP:                                                                  # wipe 連映像一起刪了。釘好的那種，ctl init 會自己再拿一次
    must(run('sh', '-c', 'env -u DOCKER_HOST -u DOCKER_CONFIG docker save irl-relay-app:dev | docker load -q'))
must(ctl('init'))
code, text = ctl('restore', '-', input=plain)
check('用新的主金鑰還原：拒絕，沒有動任何資料', code != 0 and '另一把主金鑰' in text, text.splitlines()[0][:60] if text else '')
(ROOT / 'secrets/dash.key').write_text(key)                              # 照訊息說的做：放回原本的主金鑰，再試一次
t = time.time()
must(ctl('restore', '-', input=plain))
phone = f.phone()
check('原本的推流碼還能用', wait(lambda: f.online('out'), 20) is not None, f'restore {time.time() - t:.1f} 秒')
check('自動開播也還在', wait(f.on_twitch, 20) is not None)
lost(phone)

section('從頭到尾')
check('站長自己的直播是同一條連線', owner()['id'] == first)
check('正式環境的防火牆規則沒有變', firewall() == rules)
done()

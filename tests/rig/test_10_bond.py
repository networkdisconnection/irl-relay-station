"""聚合：手機同時用行動數據和 Wi-Fi。一個變差、斷掉、換成別的，觀眾都不能有感覺。

手機這一頭用 BELABOX 原本的程式（srtla_send），手機的 App 都照它做。它在 road 裡，每個網路各有一張網卡，線路各自用 tc 弄壞：eth0 是行動數據，eth1 是 Wi-Fi。
"""
import os
import signal
import time

from rig import (PUBLIC, ROAD, WORK, User, card_seen, check, detail, done, flaws, frames, holes, owner, must, net, numbers, quality, road, run, running, section, spawn, start, sweep,
                 unfilled, used, wait)

MOBILE, WIFI, CAFE = '198.51.100.50', '198.51.100.52', '198.51.100.53'          # 行動數據；兩個不同的 Wi-Fi
DEAD = 'loss 100%', 'loss 100%'


def bond(f, port=6000, **change):
    """用聚合的手機。跟 App 一樣，斷掉之後兩個程式都會自己重來。"""
    use(port, MOBILE, WIFI)
    spawn('bash', '-c', 'while :; do "$@"; sleep 1; done', '_', '/tmp/srtla/srtla_send', port, PUBLIC, 8892, WORK / f'nets-{port}', ns=ROAD)
    return start(f, at=f'127.0.0.1:{port}', **change)


def use(port, *ips):
    """手機現在有哪些網路。"""
    (WORK / f'nets-{port}').write_text('\n'.join(ips) + '\n')
    run('pkill', '-HUP', '-f', f'^/tmp/srtla/srtla_send {port} ')


def nets(f):
    """網頁上說的：手機的每個網路各送了多少 kbps。"""
    return (f.get('/api/me/state')['phone'] or {}).get('nets') or []


def smooth(f, seconds):
    """這幾秒，觀眾是不是每一格都收到，而且從頭到尾是同一條連線。回傳 (是不是, 說明)。"""
    c, line = f.conn(), f.on_twitch()
    card = card_seen(f, seconds)
    count, gap = frames(f, seconds)
    return not card and len(c) == 1 and f.conn() == c and f.on_twitch() == line and gap < 60, f'{count} 格，最多隔 {gap} 毫秒；{numbers(detail(f))}；{nets(f)} kbps'


def quiet():
    quality()
    quality(which=1)


running()
road(MOBILE, f'{WIFI}/31')
for i, ips in enumerate(((MOBILE,), (WIFI, CAFE))):
    net('road', 'ip', 'route', 'add', '198.51.100.0/24', 'dev', f'eth{i}', 'table', 100 + i)
    for ip in ips:
        net('road', 'ip', 'addr', 'add', f'{ip}/32', 'dev', f'eth{i}')
        net('road', 'ip', 'rule', 'add', 'from', ip, 'table', 100 + i)      # 從哪個位址送，就走哪張網卡
net('road', 'ip', 'route', 'add', '198.51.100.0/24', 'dev', 'eth0', 'src', MOBILE)

section('兩個網路都不夠快：行動數據 5 Mbps、Wi-Fi 4 Mbps，直播要 6.5 Mbps')
quality('delay 50ms 15ms loss 0.5% rate 5mbit limit 400', 'delay 50ms 15ms')
quality('delay 15ms 5ms loss 0.2% rate 4mbit limit 400', 'delay 15ms 5ms', which=1)
f = User()
alone = start(f)
ok, t = wait(f.on_twitch), time.time()
card = card_seen(f, 20)                                       # 壞得夠嚴重時會換成離線卡，觀眾的畫面反而一格都不少，所以下面看的是封包
time.sleep(max(0, 20 - (time.time() - t)))
x, gone = detail(f), holes(f.key)
check('對照：只用行動數據，一直有封包補不回來', ok is not None and (not x or unfilled(x) > 500), f'觀眾少收到 {gone} 格，{"有" if card else "沒有"}看到離線卡；{numbers(x)}')
os.killpg(alone.pid, signal.SIGKILL)
line = f.on_twitch()
wait(lambda: not f.online('live'), 20)
bond(f)
ok = wait(lambda: f.online('out') and len(nets(f)) == 2, 30)
check('改成聚合：連線碼不變，Twitch 同一條', ok is not None and f.on_twitch() == line, f'{ok} 秒')
time.sleep(5)                                                 # 剛接上時，還不知道兩個網路差多少
check('觀眾收到每一格', *smooth(f, 35))
check('兩個網路都有在用', len(nets(f)) == 2 and min(nets(f)) > 1000, f'{nets(f)} kbps')

section('走出飯店：Wi-Fi 斷掉')
quality('delay 50ms 15ms loss 0.5% rate 20mbit', 'delay 50ms 15ms')
time.sleep(5)
quality(*DEAD, which=1)
check('觀眾完全沒感覺', *smooth(f, 20))
check('網頁說得出只剩一個網路', wait(lambda: len(nets(f)) == 1, 5) is not None, f'{nets(f)} kbps')

section('走進咖啡廳：接上另一個 Wi-Fi，換行動數據斷掉')
quality('delay 20ms 5ms rate 20mbit', 'delay 20ms 5ms', which=1)
use(6000, MOBILE, CAFE)
ok = wait(lambda: len(nets(f)) == 2, 15)
check('新的 Wi-Fi 加進同一支手機', ok is not None, f'{ok} 秒，{nets(f)} kbps')
time.sleep(10)
quality(*DEAD)
check('觀眾完全沒感覺', *smooth(f, 20))
quality('delay 50ms 15ms rate 20mbit', 'delay 50ms 15ms')
ok = wait(lambda: len(nets(f)) == 2, 15)
check('行動數據回來，又是兩個網路', ok is not None, f'{ok} 秒')

section('兩個都斷 12 秒')
quality(*DEAD)
quality(*DEAD, which=1)
t = time.time()
card = wait(lambda: not f.online('out'), 12)
time.sleep(max(0, 12 - (time.time() - t)))
quiet()
back = wait(lambda: f.online('out'), 40)
check('出現離線卡，訊號回來就自己接上，Twitch 同一條', card is not None and back is not None and f.on_twitch() == line, f'{card} 秒後換成離線卡，訊號回來 {back} 秒後接上')

section('接收的程式重開')
time.sleep(8)
must(run('docker', 'compose', 'restart', 'bond'))
gone = wait(lambda: not f.online('out'), 15)
back = wait(lambda: f.online('out') and len(nets(f)) == 2, 60)
check('手機自己連回來，Twitch 同一條', back is not None and f.on_twitch() == line, f'{gone} 秒後斷線，再過 {back} 秒接上')

section('有人對 8892 一直送假的註冊，每秒 10,000 個')
FLOOD = f'''
import os, socket, time
s, t, n = socket.socket(socket.AF_INET, socket.SOCK_DGRAM), time.time(), 0
d = [b"\\x92\\x00" + os.urandom(256) for _ in range(64)]
while time.time() - t < 15:
    while n < (time.time() - t) * 10000:
        s.sendto(d[n % 64], ("{PUBLIC}", 8892)); n += 1
    time.sleep(.001)
print(n)
'''
time.sleep(8)
m, a, t = owner(), used('bond'), time.time()
sent = spawn('python3', '-I', '-c', FLOOD)
check('正在播的使用者完全沒感覺', *smooth(f, 15))
b, now = used('bond'), owner()
check('站長自己的直播沒斷，也沒有沒補回來的封包', now['id'] == m['id'] and unfilled(now) == unfilled(m), f'接收的程式用了 {(b[0] - a[0]) / (time.time() - t):.2f} 核')
sent.wait()

section('連不上的手機')
for i, (what, phrase, why) in enumerate((('passphrase 不對', 'x' * 40, 'nopass'), ('App 沒有送出 passphrase（IRL Pro 就是這樣）', '', 'bonded'))):
    if i:
        g.leave()
    g = User()
    p = bond(g, 6001 + i, passphrase=phrase)
    ok = wait(lambda: g.get('/api/me/state')['refused'] == why, 15)
    check(f'{what}：連不上，網站說得出原因', ok is not None and not g.conn(), f"{g.get('/api/me/state')['refused']}，{ok} 秒")
    os.killpg(p.pid, signal.SIGKILL)
    time.sleep(2)                                             # log 只寫到秒，下一位才不會看到這一支的
check('別人的直播不受影響', f.online('out') and f.on_twitch() == line)

section('三支手機同時用聚合（1080p，6.5 Mbps）')
sweep()
f.leave()
quality('delay 40ms 15ms loss 0.3% rate 40mbit', 'delay 40ms 15ms')
quality('delay 15ms 5ms loss 0.1% rate 40mbit', 'delay 15ms 5ms', which=1)
all_three = g, User(), User()
for i, x in enumerate(all_three):
    bond(x, 6010 + i)
ok = wait(lambda: all(x.on_twitch() and len(nets(x)) == 2 for x in all_three), 60)
check('都連得上', ok is not None, f'{ok} 秒')
time.sleep(10)
first, cpu, t = [x.conn() for x in all_three], used('bond'), time.time()
time.sleep(40)
busy, held = ((b - a) / (time.time() - t) for a, b in zip(cpu, used('bond')))
check('CPU 離上限還很遠', busy < .25 and held < .02, f'平均 {busy:.2f} 核，上限 0.5 核，被擋住的時間 {held:.1%}')
check('都是同一條連線', [x.conn() for x in all_three] == first, '；'.join(numbers(detail(x)) for x in all_three))
for x in all_three:
    count, gap = frames(x, 35)
    check('觀眾收到每一格', gap < 60, f'{count} 格，最多隔 {gap} 毫秒，{nets(x)} kbps')
# 掉的封包有沒有都補回來，不能看 MediaMTX 的數字：有個網路頓一下，晚到的封包它也會放回原位，但還是算成沒有補回來。
# 要看觀眾收到的：真的少了封包，MediaMTX 會把那一格整個丟掉，所以是少一格，不會解不開
for x in all_three:
    x.leave()                                                 # 手機還在送的時候就下播，最後一格才會是完整的
for x in all_three:
    (tapes, bad), gone = flaws(x), holes(x.key)
    check('掉的封包都補得回來：從頭到尾一格都沒少，也都是好的', tapes == 1 and not bad and not gone, f'{tapes} 個檔案，少了 {gone} 格，{len(bad)} 個錯誤 {bad[:3]}')

section('log')
sweep()
time.sleep(20)
text = run('docker', 'compose', 'logs', '--no-log-prefix', 'bond')[1]
check('說得出手機用了幾個網路', '用了 2 個網路' in text and '離開了' in text, text.splitlines()[-1] if text else '')
check('沒有 IP，也沒有連線碼', not any(x in text for x in (MOBILE, WIFI, CAFE, *(y for u in (f, *all_three) for y in (u.secret, u.phrase, u.code)))))
run('ip', 'netns', 'del', 'road')
done()

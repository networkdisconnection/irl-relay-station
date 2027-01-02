"""連到一半換了連接埠：有的路由器、寬頻業者、加速器會這樣。第一次會斷一下，之後再怎麼換，觀眾都不能有感覺。沒有換過的人，不能走到 roam 那裡。

外面的網路（ext）是一台這樣的路由器，用核心真的 NAT（rig.py 的 router 和 swap）。
"""
import re
import subprocess
import time

from rig import (EXT, OUTSIDE, PUBLIC, ROAD, ROOT, User, address, check, detail, done, fetch, flaws, frames, must, net, owner, road, router, run, running, section, smooth, spawn, start, swap, sweep,
                 unfilled, used, wait)

MOBILE, WIFI, STRANGER = '198.51.100.50', '198.51.100.51', '198.51.100.60'        # 另一位使用者的行動數據和 Wi-Fi，和不認識的人。都不經過那台路由器
SRT = '''
import os, socket, struct, sys, time
def hello(): return struct.pack('!IIII', 0x80000000, 0, 0, 0) + struct.pack('!IHHIIIIII16x', 4, 0, 2, 7, 1500, 8192, 1, int.from_bytes(os.urandom(4)) >> 2, 0)
def half(n): return bytes(12) + os.urandom(4) + bytes(n)
def sock(who=''):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind((who, 0)); return s
'''


def where(f):
    """MediaMTX 看到手機從哪裡來。"""
    return detail(f).get('remoteAddr', ':').split(':')[0]


def moved():
    """roam 接著的連線，中間各換過幾次。"""
    return list(fetch(address('roam'), 8000, '/').get('moves', {}).values())


def listed():
    """隔離規則記下來的 IP。"""
    return set(re.findall(r'([\d.]+) \. 8891', must(run('nft', 'list', 'set', 'inet', 'irl_relay', 'moved'))))


def knock(ns, port, n=40):
    """n 個人各打一次招呼，每個都是新的連線。回傳有幾個得到 SRT 的回答。"""
    code = SRT + f'''
S = []
for _ in range({n}):
    s = sock(); s.sendto(hello(), ("{PUBLIC}", {port})); S.append(s); time.sleep(.1)
time.sleep(1); got = 0
for s in S:
    s.setblocking(False)
    try: got += s.recv(99)[:2] == b"\\x80\\0"
    except OSError: pass
print(got)'''
    return int(must(run(*ns, 'python3', '-I', '-c', code)))


def flood(rate, seconds, what, sockets=1):
    """不認識的人一直送，每秒 rate 個。what：hello()＝打招呼，half(n)＝連到一半的，後面還有 n 個位元組。"""
    return spawn('python3', '-I', '-c', SRT + f'''
S, d, t, n = [sock("{STRANGER}") for _ in range({sockets})], [{what} for _ in range(256)], time.time(), 0
while time.time() - t < {seconds}:
    while n < (time.time() - t) * {rate}:
        S[n % {sockets}].sendto(d[n % 256], ("{PUBLIC}", 8891)); n += 1
    time.sleep(.001)''', ns=ROAD)


def every(seconds, work):
    """給 smooth 用：每隔幾秒做一次。"""
    at = [time.time()]

    def go():
        if time.time() >= at[0] + seconds:
            at[0] += seconds
            work()
    return go


running()
run('nft', 'flush', 'set', 'inet', 'irl_relay', 'moved')      # 前面的測試可能留下了記錄
road('198.51.100.48/28')
for ip in MOBILE, WIFI, STRANGER:
    net('road', 'ip', 'addr', 'add', f'{ip}/32', 'dev', 'eth0')
net('road', 'ip', 'route', 'add', '198.51.100.0/24', 'dev', 'eth0', 'src', MOBILE)

section('手機後面有一台路由器，還沒有換過連接埠')
router('meta skuid 0')
f = User()
start(f, ns=EXT)
ok = wait(f.on_twitch)
line = f.on_twitch()
check('直接到 MediaMTX，不經過 roam', ok is not None and where(f) == OUTSIDE and moved() == [] and not listed(), f'{ok} 秒，{moved()}')
time.sleep(8)

section('第一次換')
c = f.conn()
swap()
gone = wait(lambda: f.conn() != c, 25)
back = wait(lambda: len(f.conn()) == 1 and f.online('live') and f.online('out'), 40)
check('還認不得，所以斷一下，自己連回來，Twitch 同一條', gone is not None and back is not None and f.on_twitch() == line, f'{gone} 秒後斷線，再 {back} 秒接上')
check('這次改由 roam 接著', where(f) == address('roam') and moved() == [0] and listed() == {OUTSIDE}, f'{moved()}')
time.sleep(10)

section('之後每 5 秒換一次')
ok, info = smooth(f, 45, every(5, swap))
check('觀眾完全沒感覺，從頭到尾是同一條連線', ok, info)
ok = wait(lambda: [f.get('/api/me/state')['phone']['moves']] == moved(), 10)      # 最後一次可能剛剛才換，網頁每 2 秒問一次
check('網頁說得出換過幾次', ok is not None and moved()[0] >= 8, f'{moved()[0]} 次')
check('浪費的重送不多', detail(f)['packetsReceivedLoss'] < .01 * detail(f)['packetsReceived'], f"缺過 {detail(f)['packetsReceivedLoss']} 個，收到 {detail(f)['packetsReceived']} 個")

section('沒有換過的人')
g = User()
start(g, ns=ROAD)
ok = wait(g.on_twitch)
check('照舊直接到 MediaMTX', ok is not None and where(g) == MOBILE and len(moved()) == 1, f'{ok} 秒')
time.sleep(8)

section('沒有換過的人，手機從行動數據換到 Wi-Fi，再換回來')
for ip in WIFI, MOBILE:                                       # IP 變了，App 還拿著原來的連線一直送
    c = g.conn()
    net('road', 'ip', 'route', 'replace', '198.51.100.0/24', 'dev', 'eth0', 'src', ip)
    back = wait(lambda: len(g.conn()) == 1 and g.conn() != c and g.online('live') and g.online('out'), 40)
    check('跟以前一樣重新連線，還是直接到 MediaMTX', back is not None and where(g) == ip and listed() == {OUTSIDE}, f'{back} 秒')
    time.sleep(5)

section('有人換了連接埠，舊的那條還一直在送，每秒 800 個')
p = flood(800, 9, 'half(1316)')
time.sleep(2)
got = knock(ROAD, 8891)
p.wait()
check('別人照樣連得進來；編號亂寫的，不會被記下來', got == 40 and listed() == {OUTSIDE}, f'40 個人裡，有回答的 {got} 個')

section('有人一直送假的給 roam，每秒 10,000 個')
must(run('nft', 'add', 'element', 'inet', 'irl_relay', 'moved', f'{{ {STRANGER} . 8891 timeout 1m }}'))       # 就當作他也換過連接埠：不然他的招呼不會到 roam
m, a, t, c = owner(), used('roam'), time.time(), g.conn()
fake = flood(5000, 16, 'half(44)', 64), flood(5000, 16, 'hello()', 64)
ok, info = smooth(f, 15, every(5, swap))
count, gap = frames(g, 13)
b, now = used('roam'), owner()
check('經過 roam 的使用者完全沒感覺，連接埠還一直在換', ok, info)
check('直接連的使用者也是', g.conn() == c and gap < 60, f'{count} 格，最多隔 {gap} 毫秒')
check('站長自己的直播沒斷，也沒有沒補回來的封包', now['id'] == m['id'] and unfilled(now) == unfilled(m), f'roam 用了 {(b[0] - a[0]) / (time.time() - t):.2f} 核')
for p in fake:
    p.wait()

section('別的容器被入侵，冒充 roam')
CLAIM = '''
import socket, sys, time
from relay.guard import gateway
s, got, end = socket.socket(socket.AF_INET, socket.SOCK_DGRAM), 0, time.time() + 14
s.bind(("0.0.0.0", int(sys.argv[1]))); s.settimeout(.2)
while time.time() < end:
    s.sendto(bytes(16), (gateway(), 9))
    try: s.recv(2048); got += 1
    except OSError: pass
print(got)'''


def claim(port, *knocks):
    """bond 說這個埠由它收。回傳 (規則現在記的是不是它, 它收到幾個, 有回答的各幾個)。"""
    p = spawn('docker', 'compose', 'exec', '-T', 'bond', 'python', '-c', CLAIM, port, ns=(), cwd=ROOT, stdout=subprocess.PIPE, text=True)
    time.sleep(4)
    who = rf"\b{port} [^,}}]*: {re.escape(address('bond'))}\b"      # roam 也每 3 秒說一次，剛說完的那一瞬間，記的是它。所以不能只看一眼
    mine = wait(lambda: re.search(who, must(run('nft', 'list', 'map', 'inet', 'irl_relay', 'roam'))), 3) is not None
    got = [knock(*x, 20) for x in knocks]
    return mine, int(p.communicate()[0]), got


mine, stolen, got = claim(8890, (EXT, 8890), (ROAD, 8890))
check('說要收正式環境的埠：沒有用，換過和沒有換過的人都還是連到正式環境', mine and stolen == 0 and got == [20, 20] and owner()['id'] == m['id'], f'各 20 個人，有回答的 {got} 個，它收到 {stolen} 個')
mine, stolen, got = claim(8891, (EXT, 8891), (ROAD, 8891))
check('說要收使用者的埠：它一個封包都收不到，沒有換過的人不受影響', mine and stolen == 0 and got[1] == 20 and g.conn() == c, f'各 20 個人，有回答的 {got} 個，它收到 {stolen} 個')
ok = wait(lambda: knock(EXT, 8891, 1) == 1, 20)
check('它停了之後，換過的人又連得進來', ok is not None, f'{ok} 秒')

section('roam 重開')
before = f.conn()
must(run('docker', 'compose', 'restart', 'roam'))
back = wait(lambda: len(f.conn()) == 1 and f.conn() != before and f.online('live') and f.online('out'), 60)
check('手機自己連回來，Twitch 同一條', back is not None and f.on_twitch() == line, f'{back} 秒')
check('還是由 roam 接著；直接連的使用者不受影響', where(f) == address('roam') and g.conn() == c, f'{moved()}')
time.sleep(8)
ok, info = smooth(f, 15, every(4, swap))
check('換了還是沒感覺', ok, info)

section('roam 沒有在跑')
must(run('docker', 'compose', 'stop', 'roam'))
back = wait(lambda: where(f) == OUTSIDE and f.online('live') and f.online('out'), 60)
check('跟沒有它的時候一樣：直接到 MediaMTX，Twitch 同一條', back is not None and f.on_twitch() == line and g.conn() == c, f'{back} 秒')
must(run('docker', 'compose', 'start', 'roam'))
time.sleep(10)
swap()
back = wait(lambda: where(f) == address('roam') and f.online('out'), 60)
check('它回來之後，又由它接著', back is not None and f.on_twitch() == line, f'{back} 秒')
time.sleep(5)

section('觀眾收到的，從頭到尾')
for x in f, g:
    x.leave()                                                 # 手機還在送的時候就下播，最後一格才會是完整的
for who, x in ('一直換連接埠的', f), ('沒有換過的', g):
    tapes, bad = flaws(x)
    check(f'{who}：沒有解不開的', tapes and not bad, f'{tapes} 個檔案，{len(bad)} 個錯誤 {bad[:3]}')      # 斷過線的，錄影會分成幾個檔案

section('log')
sweep()
time.sleep(18)
text = run('docker', 'compose', 'logs', '--no-log-prefix', 'roam')[1]
check('說得出接過幾條、換過幾次', '接著一條連線' in text and '次連接埠' in text, text.splitlines()[-1] if text else '')
check('沒有 IP，也沒有連線碼', not any(x in text for x in (OUTSIDE, MOBILE, WIFI, STRANGER, *(y for u in (f, g) for y in (u.secret, u.phrase, u.code)))))
router()
run('nft', 'flush', 'set', 'inet', 'irl_relay', 'moved')
run('ip', 'netns', 'del', 'road')
done()

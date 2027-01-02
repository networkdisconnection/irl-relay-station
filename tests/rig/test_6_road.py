"""上路會遇到的：網路很差、短暫沒訊號、5G 換成 Wi-Fi、Twitch 那邊斷掉，還有三位使用者跟站長同時播。

手機放在自己的 namespace（road），中間的線路用 tc 弄壞。它有兩個公網 IP，換網路就是換成另一個。
手機跟 Moblin 一樣用 3 秒的緩衝，斷線會自己一直重連。
"""
import base64
import json
import subprocess
import time
import uuid

from rig import (EXT, FFMPEG, PUBLIC, WORK, User, card_seen, check, ctl, detail, done, frames, goodbye, limit, owner, must, net, numbers, quality, relay, road, run, running,
                 section, setting, spawn, start, sweep, twitch, unfilled, used, wait)

MOBILE, WIFI = '198.51.100.50', '198.51.100.51'


def move(ip):
    """手機換到另一個網路。"""
    net('road', 'ip', 'addr', 'flush', 'dev', 'eth0')
    net('road', 'ip', 'addr', 'add', f'{ip}/24', 'dev', 'eth0')


running()
road(f'{MOBILE}/31')
move(MOBILE)

section('網路很差：上傳只有 20 Mbps、來回 120 毫秒、忽快忽慢，掉 3% 的封包')
quality('delay 60ms 25ms loss 3% rate 20mbit', 'delay 60ms 25ms loss 1% rate 50mbit')          # 有寫 rate，封包才不會前後顛倒。手機網路就是這樣
f = User()
start(f)
ok = wait(f.on_twitch)
check('連得上，也自動開播', ok is not None, f'{ok} 秒')
line, c = f.on_twitch(), f.conn()
seen, x = card_seen(f, 45), detail(f)
check('45 秒都是同一條連線，沒有出現離線卡', not seen and f.conn() == c and f.on_twitch() == line)
count, gap = frames(f, 40)
check('掉的封包都補回來了，觀眾收到每一格', x.get('packetsReceivedLoss', 0) > 100 and count > 1100 and gap < 60, f'{count} 格，最多隔 {gap} 毫秒；{numbers(x)}')
got = f.get('/api/me/state')
phone = got['phone']
check('網頁上的延遲和掉包是對的，也沒有亂說沒補回來', got['state'] == 'ok' and phone['rtt'] > 80 and 1.5 < phone['loss'] < 5 and phone['lost'] == 0,
      f"{got['state']}，{phone['rtt']} 毫秒，掉包 {phone['loss']}%，沒補回來 {phone['lost']}")

section('更差：連封包的順序都亂掉')
quality('delay 60ms 25ms loss 3%', 'delay 60ms 25ms loss 1%')
seen, x = card_seen(f, 30), detail(f)
count, gap = frames(f, 25)
check('觀眾還是收到每一格，沒有離線卡，同一條連線', not seen and f.conn() == c and gap < 60, f'{count} 格，最多隔 {gap} 毫秒；{numbers(x)}')
phone = f.get('/api/me/state')['phone']
check('網頁沒有把順序亂掉的當成沒補回來', phone['lost'] == 0 and phone['loss'] < 8, f"掉包 {phone['loss']}%，沒補回來 {phone['lost']}")
quality()
check('線路好了以後就正常', wait(lambda: f.online('out') and f.state() == 'ok', 40) is not None and f.on_twitch() == line, f.state())
time.sleep(10)
c = f.conn()

section('完全沒訊號 2 秒')
quality('loss 100%', 'loss 100%')
time.sleep(2)
quality()
seen, before = card_seen(f, 12), f.get('/api/me/state')['phone']['lost']
count, gap = frames(f, 14)
check('觀眾完全沒感覺：同一條連線，每一格都在', not seen and f.conn() == c and f.on_twitch() == line and gap < 60 and before == 0, f'{count} 格，最多隔 {gap} 毫秒；沒補回來 {before}')

section('完全沒訊號 4 秒：比手機的緩衝（3 秒）久，會少一小段')
quality('loss 100%', 'loss 100%')
time.sleep(4)
quality()
seen = card_seen(f, 12)
ok, now = wait(lambda: f.state() == 'ok', 20), f.get('/api/me/state')['phone']['lost']
count, gap = frames(f, 14)
check('畫面頓一下就恢復，沒有離線卡，Twitch 同一條', not seen and ok is not None and f.on_twitch() == line and 100 < gap < 4000, f'停了 {gap} 毫秒')
check('網頁說得出有封包沒補回來', now - before > 100, f'{now - before} 個')

section('完全沒訊號 12 秒')
quality('loss 100%', 'loss 100%')
t = time.time()
card = wait(lambda: not f.online('out'), 12)
time.sleep(max(0, 12 - (time.time() - t)))
quality()
back = wait(lambda: f.online('out'), 30)
check('出現離線卡，訊號回來就自己接上，Twitch 同一條', card is not None and back is not None and f.on_twitch() == line, f'{card} 秒後換成離線卡，訊號回來 {back} 秒後接上')

section('網路變慢卻不丟掉封包：全部在手機那邊排隊，畫面越來越晚')
time.sleep(8)
c = f.conn()
quality('rate 800kbit limit 20000')                          # 手機每秒送 6.5 Mbps，多出來的都在排隊
cut = wait(lambda: f.conn() != c, 60)
quality()
back = wait(lambda: f.online('out') and f.state() == 'ok', 40)
x, e = detail(f), f.get('/api/me/state')['events'][0]
check('晚了 10 秒以上，就讓手機重新連線，回到現在的畫面', cut is not None and back is not None and x.get('msRTT', 1e9) < 1000,
      f"{cut} 秒後切斷，線路恢復 {back} 秒後接上，網路延遲 {x.get('msRTT', 0):.0f} 毫秒")
check('時間軸寫得出晚了幾秒，不是寫斷線，Twitch 同一條', e['kind'] == 'late' and e['info'].get('secs', 0) >= 10 and f.on_twitch() == line, f"{e['kind']} {e['info']}")

section('5G 換成 Wi-Fi：IP 變了，舊的連線還掛在那裡')
time.sleep(8)
move(WIFI)
moved = wait(lambda: detail(f).get('remoteAddr', '').startswith(WIFI + ':'), 40)
ok = wait(lambda: f.online('out'), 20)
check('用新的 IP 接上，Twitch 同一條', moved is not None and ok is not None and f.on_twitch() == line, f'{moved} 秒')

section('Twitch 那邊斷掉 15 秒')
time.sleep(5)
c, t = f.conn(), time.time()
run('pkill', '-9', '-f', f'{WORK}/twitch.yml')
bad = wait(lambda: f.state() == 'twitch', 15)
time.sleep(max(0, 15 - (time.time() - t)))
check('網頁說得出是 Twitch 收不到，手機沒有斷', bad is not None and f.conn() == c, f'{bad} 秒')
with open(WORK / 'ext.log', 'ab') as log, open(WORK / 'pids', 'a') as pids:
    print(subprocess.Popen([*EXT, WORK / 'mediamtx', WORK / 'twitch.yml'], stdout=log, stderr=log, start_new_session=True).pid, file=pids)
ok = wait(f.on_twitch, 40)
check('Twitch 恢復之後自己接上，手機還是同一條', ok is not None and f.conn() == c, f'{ok} 秒')
check('狀態變回直播中', wait(lambda: f.state() == 'ok', 15) is not None, f.state())

section('送往 Twitch 的那一段自己當掉')
line = f.on_twitch()
must(run('pkill', '-9', '-f', 'relay[.]out'))
ok = wait(lambda: f.on_twitch() not in ([], line), 40)
check('自己重來，手機還是同一條', ok is not None and f.conn() == c, f'{ok} 秒')
check('沒有跟 Twitch 說結束，它才會等', goodbye(f.key, -2) != 'stream unpublished', goodbye(f.key, -2))

section('三位使用者同時播（1080p，6.5 Mbps），第三位的電腦打不開 Twitch，站長也在播')
g, h = User(), User()
pc = h.post('/api/me/obs', label='電腦', via=True)
h.sql('UPDATE channels SET tried=3 WHERE user_id=?')
start(g, EXT)
start(h, EXT)
wait(lambda: g.on_twitch() and h.online('live'))
pull, push = (f'srt://{PUBLIC}:8891?' + pc[k].split('?', 1)[1] for k in ('pull', 'push'))
spawn(*FFMPEG, '-i', pull, '-c', 'copy', '-f', 'mpegts', push + '&pkt_size=1316')              # OBS 的替身：拉下來，再原封不動送回去


def lines():
    """每一條連線：名稱 → (id, 到目前為止的位元組數)。"""
    now = {'站長的正式直播': (owner()['id'], owner()['bytesReceived'])}
    for name, who in ('第一位', f), ('第二位', g), ('第三位', h):
        now.update({f'{name}的手機': (c['id'], c['bytesReceived']) for c in [detail(who)] if c})
        now.update({f'{name}到 Twitch': (c['id'], c['bytesReceived']) for c in twitch(who.key)})
    now.update({'第三位的 OBS 送回來': (c['id'], c['bytesReceived']) for c in [detail(h, 'prog')] if c})
    now.update({'第三位的 OBS 拉畫面': (c['id'], c['bytesSent']) for c in relay('/v3/srt/conns/list')['items']
                if c['path'] == f'live/{h.code}' and c['state'] == 'read' and not c['remoteAddr'].startswith('127.')})
    return now


wait(lambda: len(lines()) == 9)
time.sleep(5)
first, before, t = lines(), {s: used(s) for s in ('mediamtx', 'app', 'out')}, time.time()
moved, pause = {k: (t, v[1]) for k, v in first.items()}, dict.fromkeys(first, 0.0)
while time.time() - t < 45:
    time.sleep(1)
    now = lines()
    for name in first:
        size = now.get(name, moved[name])[1]
        if size != moved[name][1]:
            moved[name] = time.time(), size
        pause[name] = max(pause[name], time.time() - moved[name][0])
last, spent = {**{k: ('', v[1]) for k, v in first.items()}, **lines()}, time.time() - t
check('九條連線都沒有換過，也沒有停頓', len(first) == 9 and {k: v[0] for k, v in first.items()} == {k: v[0] for k, v in last.items()} and max(pause.values()) < 3,
      '，'.join(f'{k} {(last[k][1] - first[k][1]) * 8 / spent / 1e6:.1f} Mbps' for k in first))
short = [unfilled(x) for x in (detail(g), detail(h), detail(h, 'prog'), owner())]
check('沒有沒補回來的封包', short == [0, 0, 0, 0], short)
for s in before:
    cap = limit(s)
    cpu, held = ((b - a) / spent for a, b in zip(before[s], used(s)))
    check(f'{s} 的 CPU 離上限還很遠', cpu < .5 * cap and held < .02, f'平均 {cpu:.2f} 核，上限 {cap} 核，被擋住的時間 {held:.1%}')
print('  ', must(run('docker', 'stats', '--no-stream', '--format', '{{.Name}} {{.CPUPerc}} {{.MemUsage}}', 'irl-relay-app-1', 'irl-relay-mediamtx-1', 'irl-relay-out-1')).replace('\n', '\n   '))
seen = wait(lambda: next(k for k in h.get('/api/me/keys')['keys'] if k['kind'] == 'read')['used_at'], 70)
check('設定頁看得出電腦最後用到的時間', seen is not None, f'{seen} 秒')          # 沒記到的話，90 天後那台電腦會突然沒有畫面
sweep()
for x in f, g, h:
    x.leave()

section('Cloudflare Tunnel 的容器，在這些限制下起得來')
def ids():
    return {s: must(run('docker', 'compose', 'ps', '-q', s)).strip() for s in ('app', 'mediamtx', 'tunnel')}


def fake():
    """格式對的假 token。"""
    return base64.b64encode(json.dumps({'a': 'a' * 32, 't': str(uuid.uuid4()), 's': base64.b64encode(b's' * 32).decode()}).encode()).decode()


token = fake()
setting(COMPOSE_PROFILES='tunnel', TUNNEL_TOKEN=token)
must(run('docker', 'compose', 'up', '-d', 'tunnel'))
time.sleep(10)
log = run('docker', 'compose', 'logs', '--no-log-prefix', 'tunnel')[1]
check('有在跑，只差連不到假的 Cloudflare', 'Starting tunnel' in log and 'permission denied' not in log.lower() and token not in log, log[-200:].replace('\n', ' '))
said = ctl('status')[1]
check('ctl status 說得出從外面打不開', '網站和 MediaMTX：正常' in said and '✗ 使用者的網站從外面打不開' in said and '✗ 管理頁' in said and '✗ 連不到 Twitch' in said, said[-400:].replace('\n', '  '))
must(ctl('up'))                                              # app 也讀 COMPOSE_PROFILES，先照新的起來，下面才只剩 token 不一樣
was = ids()
setting(TUNNEL_TOKEN=fake())
must(ctl('up'))
now = ids()
new = [s for s in was if now[s] != was[s]]
check('換了 token 再 ctl up：只有 Tunnel 的容器換新，正在播的不受影響', all(was.values()) and new == ['tunnel'], new)
must(run('docker', 'compose', 'rm', '-sf', 'tunnel'))
setting(COMPOSE_PROFILES='', TUNNEL_TOKEN='')
run('ip', 'netns', 'del', 'road')
done()

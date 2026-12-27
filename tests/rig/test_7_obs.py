"""真的 OBS，自己送到 Twitch：載入場景檔、電腦開機時還沒有網路、拉手機的畫面（H.264 和 H.265）、從網頁切場景、斷線、沒顯示的控制頁會不會睡著、電腦掛了。"""
import os
import re
import signal
import sys
import time

from desk import GRAY, SHOTS, Obs, Viewer, desk, window
from rig import FFMPEG, User, check, done, flaws, lost, run, running, section, stop, wait

HIDDEN = float(sys.argv[1]) if len(sys.argv) > 1 else 7      # 控制頁沒顯示時，放著幾分鐘。瀏覽器在 5 分鐘後會把沒顯示的頁面調得更慢


def no_gap(name, dark):
    """切回實況時要已經有畫面。整頁的畫面剛出現時會慢一下：這裡是軟體繪圖，藏起來的頁面要重畫，真的電腦用顯示卡不會。"""
    late = [d for d in dark if d[2] in ('實況', '低碼率')]
    for at, _, _ in late:
        run(*FFMPEG, '-y', '-ss', max(0, at - .5), '-i', viewer.tape(), '-t', '2', '-vf', 'fps=8,scale=320:-1,tile=4x4', '-frames:v', '1', SHOTS / f'dark-{at:.0f}.png')
    check(name, sum(d for _, d, _ in late) <= .3 and all(d <= 1 for _, d, _ in dark), dark)


def state():
    return f.get('/api/me/state')


def whole():
    """還是同一場的話是空的。不是的話，說出是誰結束的：noobs＝太久看不到 OBS，obs＝以為 OBS 停了。"""
    s = state()
    return '' if s['since'] == since else f"，中繼站算成新的一場：{[(e['kind'], e['info'].get('by')) for e in s['events'] if e['kind'] in ('start', 'end')]}"


def scene_is(role):
    return lambda: (state()['agent'] or {}).get('scene') == role


# ── 準備 ──
running(300)
web = desk()
f = User(obs=True)
obs = Obs(f, f.post('/api/me/obs', label='電腦'))
viewer = Viewer(f, obs)
picture, spot, keep, black = viewer.picture, viewer.spot, viewer.keep, viewer.black

section('載入場景檔，連上中繼站')
obs.start()
ok = wait(lambda: state()['agent'], 90)
time.sleep(8)
window('start')
check('控制頁連上了：看得到開場、有開播和下播的權限', state()['agent'] == {'scene': 'open', 'streaming': False, 'full': True}, f"{ok} 秒，{state()['agent']}")
print('   ', '，'.join(re.findall(r'(?:OBS \d|CEF Version)[^\n]*', obs.log())[:2]), flush=True)
if not state()['agent']:
    print(obs.log()[-6000:])
    done()

section('電腦重新開機，OBS 比網路早開')
obs.quit()
web.down()
obs.start()
time.sleep(25)
window('offline')
web.up()
ok = wait(lambda: state()['agent'], 150)
check('網路通了之後，控制頁自己連上，不用有人去按重新整理', ok is not None and ok < 15, f'{ok} 秒')
if ok is None:
    obs.quit()
    obs.start()
    wait(lambda: state()['agent'], 90)
time.sleep(3)
window('back')

section('手機開始，從網頁按開播')
phone = f.phone('gray.ts', latency=3000)
ok = wait(lambda: state()['obs'], 40)
check('OBS 拉到手機的畫面', ok is not None, f'{ok} 秒')
time.sleep(5)
t = time.time()
f.do('start')
check('OBS 開始送到 Twitch', wait(f.on_twitch, 15) is not None and state()['state'] == 'ok', f'{time.time() - t:.1f} 秒')
ok = wait(picture, 20)
check('觀眾看到手機的畫面', ok is not None, f'{time.time() - t:.1f} 秒')
line, since = f.on_twitch(), state()['since']
time.sleep(4)
keep('live')
window('live')

section('浮層：開關功能')
bright = spot()[1]
check('左上角有天氣或時間', bright < 90, bright)
t = time.time()
for name in ('weather', 'clock'):
    f.post('/api/me/feature', name=name, on=False)
off = wait(lambda: spot()[1] in GRAY, 15)
check('關掉之後，觀眾那邊也不見了', off is not None, f'{off} 秒（含 OBS 編碼、錄影的延遲）')
for name in ('weather', 'clock'):
    f.post('/api/me/feature', name=name, on=True)
on = wait(lambda: spot()[1] < 90, 15)
check('再打開就出現', on is not None, f'{on} 秒')

section('暫離、回來')
t = time.time()
f.do('away')
took = time.time() - t
check('OBS 切到暫離', state()['state'] == 'away' and obs.scene() == '暫離', f'{took:.2f} 秒')
check('觀眾看不到手機的畫面', wait(lambda: not picture(), 10) is not None)
time.sleep(3)
keep('away')
t = time.time()
f.do('back')
check('回來', state()['state'] == 'ok' and wait(picture, 10) is not None and f.on_twitch() == line, f'{time.time() - t:.1f} 秒')

rounds = []
section('手機斷線，再連回來（5 次）')
for i in range(5):
    t = time.time()
    lost(phone)
    ok = wait(scene_is('brb'), 20)
    time.sleep(3 + 1.3 * i)
    if i == 0:
        keep('brb')
    phone = f.phone('gray.ts', latency=3000)
    live = wait(scene_is('live'), 40)
    shown = wait(picture, 20)
    rounds.append((ok, live, shown))
    print(f'    斷線 {ok} 秒後切到馬上回來；手機連回來 {live} 秒後切回實況，再 {shown} 秒看到畫面', flush=True)
    time.sleep(6)
check('每次都切過去再切回來，Twitch 同一條', all(None not in r for r in rounds) and f.on_twitch() == line)
dark = black()
no_gap('切回實況時，已經有畫面了', dark)

section('手機換成 H.265（HEVC），從這裡到最後都是')
lost(phone)
wait(scene_is('brb'), 20)
phone = f.phone('hevc.ts', latency=3000)
live = wait(scene_is('live'), 40)
shown = wait(picture, 20)
s = state()
check('OBS 看得到，觀眾也看得到，Twitch 同一條', None not in (live, shown) and s['phone']['tracks'][0] == 'H265' and s['state'] == 'ok' and f.on_twitch() == line,
      f"{live} 秒後切回實況，再 {shown} 秒看到畫面，{s['phone']['tracks']}，{s['state']}")
time.sleep(6)
keep('hevc')
no_gap('換了格式，切回實況時也已經有畫面了', black()[len(dark):])
dark = black()

section('網頁上按「重新接上畫面」')
drops = state()['drops']
f.do('rewire')
ok = wait(scene_is('brb'), 10)
back = wait(scene_is('live'), 40)
check('OBS 自己重新連上，這段時間觀眾看到馬上回來', ok is not None and back is not None and wait(picture, 20) is not None, f'{ok} 秒後切過去，再 {back} 秒切回來')
time.sleep(6)
no_gap('切回來的時候，也已經有畫面了', black()[len(dark):])
check('是我們叫它重新連接的，不算電腦斷線', state()['drops'] == drops, f"{drops} 次，之後 {state()['drops']} 次")

section(f'控制頁一直沒顯示，放 {HIDDEN:g} 分鐘')
odd, end = [], time.time() + HIDDEN * 60
while time.time() < end:
    s = state()
    if s['state'] != 'ok' or not s['agent'] or s['agent']['scene'] != 'live':
        odd.append((round(end - time.time()), s['state'], s['agent']))
    time.sleep(1)
check('一直連著，狀態沒有變過', not odd, odd[:5])
t = time.time()
f.do('away')
took = time.time() - t
f.do('back')
check('一樣馬上切得過去', took < 2, f'{took:.2f} 秒')
time.sleep(5)

section('整個中繼站連不到（網頁和 WebSocket 都不通）')
t = time.time()
web.down()
ok = wait(lambda: obs.scene() == '馬上回來', 60)
check('控制頁自己切到馬上回來', ok is not None and ok >= 10, f'{ok} 秒')       # 連續 15 秒都沒有消息才切。最後一次消息最多在斷線前 5 秒
check('網站知道看不到 OBS', wait(lambda: state()['state'] == 'noobs', 20) is not None)
time.sleep(max(0, t + 40 - time.time()))
web.up()
ok = wait(lambda: obs.scene() == '實況' and state()['state'] == 'ok', 60)       # 看 OBS 自己的紀錄。剛連回來的那一秒，網站說的還是斷線前的場景
same, why = f.on_twitch() == line, whole()
check('恢復之後自己連回來，切回實況，還是同一場', ok is not None and same and not why, f'斷了 40 秒，{ok} 秒後恢復{"" if same else "，Twitch 的連線換過"}{why}')

section('電腦忙到 7 秒沒有回應')
os.kill(obs.p.pid, signal.SIGSTOP)
time.sleep(7)
os.kill(obs.p.pid, signal.SIGCONT)
time.sleep(6)
s, why = state(), whole()
check('不會當成 OBS 停止串流，還是同一場', s['air'] == 'on' and not why and (s['agent'] or {}).get('streaming'), f"{s['state']}，{s['agent']}{why}")
wait(f.on_twitch, 15)
line = f.on_twitch()

section('電腦掛了，改成只用手機播')
c = f.conn()
t = time.time()
os.killpg(obs.p.pid, signal.SIGKILL)
ok = wait(lambda: state()['state'] == 'noobs', 40)
check('網頁說看不到 OBS', ok is not None, f'{ok} 秒')
t = time.time()
f.do('solo')
ok = wait(lambda: f.on_twitch() and f.on_twitch() != line, 15)
check('換成中繼站送，手機沒有斷', ok is not None and f.conn() == c, f'{time.time() - t:.1f} 秒')
ok = wait(lambda: state()['state'] == 'codec', 15)
check('Twitch 不收手機的 H.265，網頁說得出原因', ok is not None, state()['state'])
lost(phone)
phone = f.phone('gray.ts', latency=3000)
ok = wait(lambda: state()['state'] == 'ok' and picture(), 40)
check('手機改送 H.264 之後，觀眾看得到手機的畫面', ok is not None, f'{ok} 秒')
time.sleep(4)
keep('solo')
f.do('stop')
stop(phone)

section('觀眾收到的，從頭到尾')
tapes, bad = flaws(f)
check('影像和聲音每一格都是好的', tapes > 1 and not bad, f'{tapes} 個檔案，{len(bad)} 個錯誤 {bad[:3]}')
f.leave()
done()

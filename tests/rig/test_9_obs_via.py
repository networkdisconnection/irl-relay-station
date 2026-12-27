"""真的 OBS，電腦打不開 Twitch：OBS 照懶人包設定，把畫面送回中繼站，再由中繼站送到 Twitch。從頭到尾，送到 Twitch 的都要是同一條連線。"""
import re
import subprocess
import time

from desk import GRAY, SHOTS, USER, Obs, Viewer, cable, desk, window
from rig import FFMPEG, ROAM, User, check, done, flashes, flaws, lost, relay, router, run, running, section, stop, swap, wait


def state():
    return f.get('/api/me/state')


def agent():
    return state()['agent'] or {}


def from_obs():
    """觀眾看到的是 OBS 的實況：中間是手機的畫面，左上角有浮層。手機直接送出去的話，整片都是灰的。"""
    middle, corner = viewer.spot()
    return middle in GRAY and corner < 90


def from_phone():
    middle, corner = viewer.spot()
    return middle in GRAY and corner in GRAY


def same():
    return f.conn() == c and f.on_twitch() == line


def tries():
    """OBS 的記錄檔裡，跟連線有關的最後幾行。給人看的，網址蓋掉。"""
    rows = [re.sub(r'srt://\S+', 'srt://…', x) for x in obs.log().splitlines() if re.search(r'econnect|srt|SRT|mpegts|Streaming (St|st)|Output \'', x)]
    return ''.join(f'\n      {x[:160]}' for x in rows[-14:])


def pulls():
    """手機不在的時候，OBS 來拉畫面卻拉不到，到現在有幾次。OBS 自己的 log 只記第一次，所以看中繼站的。"""
    return run('docker', 'compose', 'exec', '-T', 'mediamtx', 'cat', '/logs/mediamtx.log')[1].count(f"no stream is available on path 'live/{f.code}'")


def pull():
    """OBS 拉手機畫面的那條連線。"""
    return [x['id'] for x in relay('/v3/srt/conns/list')['items'] if (x['path'], x['state']) == (f'live/{f.code}', 'read') and not x['remoteAddr'].startswith('127.')]


def orders():
    """中繼站自己叫 OBS 重新開始，到現在有幾次。"""
    return run('docker', 'compose', 'logs', '--no-log-prefix', 'app')[1].count('叫它重新開始')


def press(what='start'):
    """在網站按按鈕。回傳中繼站說了什麼。"""
    try:
        return f.do(what)
    except ValueError as e:
        return str(e)


def reopened():
    """OBS 斷線之後，偶爾會整個當掉（docs/decisions.md）。那就跟人一樣，重新打開它。沒有當掉的話，回傳空的。"""
    if obs.p.poll() is None:
        return ''
    how = f'OBS 當掉了（{obs.p.returncode}），重新打開之後，'
    print(f'   ※ {how}{tries()}')
    obs.crash()
    obs.start()
    wait(agent, 90)
    time.sleep(5)
    return how


def recovers(limit, what='start'):
    """等觀眾又看到 OBS 的實況。中間當掉的話，重新打開，再按 what。回傳接回來沒有、花了多久。"""
    t = time.time()
    back = wait(lambda: obs.p.poll() is not None or (f.online('out') and state()['state'] == 'ok' and from_obs()), limit)
    how = reopened()
    if how:
        press(what)
        back = wait(lambda: f.online('out') and state()['state'] == 'ok' and from_obs(), 40)
    return back is not None, f'{how}{time.time() - t:.1f} 秒後看到畫面'


def offline(name, seconds, web):
    """電腦的網路斷 seconds 秒。web：網站還連得到，只有串流不通。"""
    if reopened():
        press()
        time.sleep(6)
    cable(False, web)
    t = time.time()
    gone = wait(lambda: state()['state'] == 'noprog', 12)
    time.sleep(max(0, seconds - (time.time() - t)))
    viewer.keep(name)
    check('觀眾看到離線卡，不是黑畫面，Twitch 同一條', gone is not None and not f.online('out') and same(), f'{gone} 秒後，網頁說收不到 OBS')
    cable(True)


running(300)
web = desk()
f = User(tried=False)
obs = Obs(f, f.post('/api/me/obs', label='電腦', via=True))
f.sql('UPDATE channels SET tried=3 WHERE user_id=?')
viewer = Viewer(f, obs)

section('在網站按「開始直播」，OBS 自己開始串流')
obs.start()
ok = wait(agent, 90)
time.sleep(5)
check('控制頁連上了，可以從網站開始和結束', agent() == {'scene': 'open', 'streaming': False, 'full': True}, f'{ok} 秒，{agent()}')
if not agent():
    print(obs.log()[-6000:])
    done()
check('OBS 用的 libsrt 跟 Windows、Mac 版的一樣', obs.srt() and all(x.endswith('.1.5.2') for x in obs.srt()), obs.srt())
phone = f.phone('gray.ts', latency=3000)
check('OBS 拉得到手機的畫面', wait(lambda: state()['obs'], 40) is not None)
time.sleep(6)
c, t = f.conn(), time.time()
f.do('start')
took = time.time() - t
ok = wait(f.on_twitch, 15)
line = f.on_twitch()
check('按下去之後就開播了', ok is not None and agent()['streaming'], f'{took:.1f} 秒')
if not line:
    print(tries())
ok = wait(from_obs, 30)
check('觀眾看到 OBS 的實況畫面', ok is not None, f'從按下去算 {time.time() - t:.1f} 秒，{viewer.spot()}')
window('via')
time.sleep(12)
viewer.keep('via')
s = state()
check('狀態正常', s['state'] == 'ok' and s['prog']['ok'] and s['prog']['size'] == [640, 360], f"{s['state']}，OBS 送回來 {s['prog']['kbps']} Kbps，延遲 {s['prog']['rtt']} 毫秒")
probe = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v', '-show_entries', 'stream=has_b_frames:packet=pts_time,flags', '-of', 'csv=p=0', viewer.tape()], capture_output=True, text=True).stdout
keys = [float(x.split(',')[0]) for x in probe.splitlines() if re.match(r'[\d.]+,K', x)]
gaps = sorted(round(b - a, 1) for a, b in zip(keys, keys[1:]))
check('照懶人包的設定，兩秒一個關鍵格，沒有 B 幀', len(gaps) > 4 and gaps[len(gaps) // 2] == 2 and '\n0' in '\n' + probe.splitlines()[-1], f'{gaps}，{probe.splitlines()[-1]}')

section('暫離、回來，手機斷線')
t = time.time()
f.do('away')
check('OBS 切到暫離', agent()['scene'] == 'away' and wait(lambda: not from_obs(), 15) is not None and same(), f'{time.time() - t:.1f} 秒後，觀眾看不到手機的畫面')
f.do('back')
check('回來', wait(from_obs, 20) is not None and same())
mine, before = f.conn('prog'), pulls()
lost(phone)
gone = wait(lambda: agent().get('scene') == 'brb', 20)
check('手機斷線：OBS 切到馬上回來', gone is not None, f'{gone} 秒')
kept = []
for _ in range(60):                                          # 手機半分鐘都沒有回來。OBS 每 5 秒會再拉一次，每次都拉不到
    time.sleep(.5)
    kept.append(f.conn('prog') == mine and f.online('out'))
viewer.keep('via-brb')
again = pulls() - before
check('OBS 一直重拉手機的畫面，它送回來的那一條沒有受影響', again >= 3 and all(kept) and f.on_twitch() == line, f'重拉 {again} 次，{kept.count(False)} 次看到斷線{"" if all(kept) else tries()}')
phone = f.phone('gray.ts', latency=3000)
back = wait(lambda: agent().get('scene') == 'live', 40)
shown = wait(from_obs, 20)
c = f.conn()
check('手機連回來，OBS 切回實況', back is not None and shown is not None and f.on_twitch() == line, f'{back} 秒後切回來，再 {shown} 秒看到畫面')
time.sleep(4)

section('電腦的網路斷 15 秒，網站還連得到')
n = orders()
offline('via-cut', 15, True)
n = orders() - n
back, how = recovers(40)
check('中繼站馬上叫 OBS 重新開始，不等它自己重連', n and back and same(), f'斷線的時候叫了 {n} 次，網路好了之後 {how}{tries()}')
time.sleep(6)

section('斷得比較久，在網站按「重新開始串流」')
offline('via-cut2', 20, True)
t = time.time()
said = press()
took = time.time() - t
back, how = recovers(25)
check('不用等 OBS 自己重試，馬上就接上', back and took < 15 and same(), f'按下去 {took:.1f} 秒後完成，{how}{"" if back else said}')
time.sleep(6)

section('網路還沒好就按了「重新開始串流」：OBS 連不上，自己停了')
cable(False)
wait(lambda: state()['state'] == 'noprog', 12)
said = press()
time.sleep(8)
s = state()
window('via-stopped')                                        # 電腦上會跳出「連線失敗」的視窗。沒有人去關，也要接得回來
check('OBS 停了，不能因為這樣就下播', "'nostart'" in str(said) and (s['state'], s['air'], s['agent']['streaming']) == ('noprog', 'on', False) and same(), f"{said}，{s['state']}")
cable(True)
back, how = recovers(60)
check('網路好了，中繼站叫 OBS 再開始，不用有人在電腦旁邊', back and same(), f'{how}{"" if back else tries()}')
time.sleep(6)

section('整台電腦斷線 15 秒，控制頁也不見了')
n = orders()
offline('via-cut3', 15, False)
back, how = recovers(60)
n = orders() - n
check('控制頁連回來，中繼站就叫 OBS 重新開始，全部自己接回來', back and (n or how.startswith('OBS 當掉')) and agent().get('scene') == 'live' and same(), f'叫了 {n} 次，{how}')
time.sleep(6)

section('OBS 當掉，人重新打開，按「開始串流」')
obs.crash()
gone = wait(lambda: state()['state'] == 'noprog' and not agent(), 30)
check('觀眾看到離線卡，直播沒有結束', gone is not None and not f.online('out') and same(), f'{gone} 秒後，網頁說收不到 OBS')
t = time.time()
obs.start('--startstreaming')
ok = wait(lambda: agent() and f.online('out') and state()['state'] == 'ok' and from_obs(), 60)      # 只看畫面的話，會把離線卡也當成 OBS 的
check('同一場直播接著播', ok is not None and same() and state()['air'] == 'on', f'從打開 OBS 算 {time.time() - t:.1f} 秒')
time.sleep(6)

section('先改用手機直播，再改回電腦的 OBS')
cable(False)
wait(lambda: state()['state'] == 'noprog', 12)
t = time.time()
f.do('solo')
check('觀眾直接看到手機的畫面', wait(from_phone, 20) is not None and same(), f'{time.time() - t:.1f} 秒')
time.sleep(4)
cable(True)
no = []
for _ in range(3):                                           # 網路剛好的那幾秒，控制頁的回報可能還卡在半路，網站會說 OBS 沒有回應：跟人一樣，再按一次
    t = time.time()
    said = press('pc')
    took = time.time() - t
    if not isinstance(said, str):
        break
    no.append(f'{said}，觀眾{"還是看得到手機的畫面" if f.online("out") and from_phone() else "看不到手機的畫面！"}')
    time.sleep(3)
back, how = recovers(25, 'pc')
check('改回 OBS 的實況畫面', back and same() and state()['mode'] == 'via' and '！' not in str(no), f'按下去 {took:.1f} 秒後完成，{how}{f"，前面沒成功的：{no}" if no else ""}')
time.sleep(4)

section('電腦的連接埠一直換')
router(f'meta skuid {USER}')
swap()
gone = wait(lambda: not f.online('out'), 20)
back, how = recovers(60)
check('第一次換會斷一下，自己接回來', back and same(), f'{gone} 秒後斷線，{how}')
time.sleep(10)
mine, before, bad, t = pull() + f.conn('prog'), state()['drops'], [], time.time()
for n in range(8):
    swap()
    while time.time() < t + 5 * (n + 1):
        time.sleep(.3)
        if pull() + f.conn('prog') != mine or not f.online('out'):
            bad.append(round(time.time() - t, 1))
s = state()
check('之後每 5 秒換一次，拉畫面和送回來的都沒有斷', len(mine) == 2 and not bad and same() and (s['state'], s['drops']) == ('ok', before),
      f"{s['state']}，拉畫面的換了 {s['obs']['moves']} 次，送回來的換了 {s['prog']['moves']} 次，最近十分鐘斷過 {before} 次{f'，斷在第 {bad[:5]} 秒' if bad else ''}")

section('在網站結束直播')
f.do('stop')
check('OBS 也停止串流，手機沒有斷', wait(lambda: not f.on_twitch(), 10) is not None and wait(lambda: not agent()['streaming'], 10) is not None and f.conn() == c)
time.sleep(5)
check('不會又自己播出去', not f.on_twitch() and state()['air'] == 'off')

section('電腦重新開機，在 OBS 按「開始串流」')
obs.quit()
router()                                                    # OBS 關了才拿掉。早一點的話，等於它說「我要停了」的時候又換了一次，中繼站聽不到
if not ROAM:                                                # 全部經過 roam 的那一輪，名單要一直在
    run('nft', 'flush', 'set', 'inet', 'irl_relay', 'moved')
t = time.time()
obs.start('--startstreaming')
ok = wait(f.on_twitch, 40)
line = f.on_twitch()
check('自動開播', ok is not None, f'OBS 開好之後 {ok} 秒')
shown = wait(lambda: viewer.picture() or viewer.spot()[0] > 0, 20)
time.sleep(8)
viewer.keep('via-start')
check('控制頁也連上了', agent().get('streaming') is True and state()['state'] in ('ok', 'join'), state()['state'])

section('手機斷線兩次，每次連回來，聲音和畫面都要對得上')
back = []
for _ in range(2):
    lost(phone)
    wait(lambda: agent().get('scene') == 'brb', 20)
    phone = f.phone('sync.ts', latency=3000)                 # 每秒閃一下白畫面，同時嗶一聲
    back.append(wait(lambda: agent().get('scene') == 'live', 40))
    time.sleep(15)
f.do('stop')
wait(lambda: not agent().get('streaming'), 10)
obs.quit()

section('OBS 沒有設定串流伺服器，在網站按「開始直播」')
obs.aim('')
obs.start()
ok = wait(agent, 90)
time.sleep(5)
said = press()
check('網站說 OBS 沒有開始串流，不是說它沒有回應', "'nostart'" in str(said) and agent() and not f.on_twitch() and state()['air'] == 'off', f'{ok} 秒連上，{said}')
stop(phone)
obs.quit()

section('觀眾收到的，從頭到尾')
n, bad = flaws(f)
got, last = [], -99
for at, ms in flashes(viewer.tape()):
    if at - last > 10:                                       # 手機每連回來一次，算一組
        got.append([])
    got[-1].append(ms)
    last = at
# OBS 每次重新連上都會重新對時間，差多少每次不一樣：聲音早 0 到 0.1 秒。要抓的是愈差愈多，那會是好幾秒。
# 每組頭尾那一下不看：剛好在切場景或斷線，聲音可能還沒有到
good = [len(x) >= 7 and None not in x[1:-1] and max(map(abs, x[1:-1])) <= 150 for x in got]
check('每次閃光都有嗶聲，聲音和畫面差不到 0.15 秒', None not in back and good == [True, True], f'{back} 秒後切回實況；每次連回來一組（毫秒，正數是聲音晚，None 是沒有聲音）：{got}')
check('影像和聲音每一格都是好的', n > 1 and not bad, f'{n} 個檔案，{len(bad)} 個錯誤 {bad[:3]}')
run(*FFMPEG, '-y', '-i', viewer.tape(), '-vf', 'fps=1,scale=320:-1,tile=6x4', '-frames:v', '1', SHOTS / 'via-start-tape.png')
f.leave()
done()

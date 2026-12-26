"""電腦打不開 Twitch 的走法：手機 → 中繼站 → 電腦的 OBS → 中繼站 → Twitch。從頭到尾，送到 Twitch 的都要是同一條連線。

這裡的 OBS 用 ffmpeg 代替，控制頁不在，所以都由中繼站自己判斷。真的 OBS 在 test_9_obs_via.py。
手機送的是彩色的測試畫面，OBS 送回來的是一片藍，所以看得出觀眾看到的是哪一個。
"""
import time

from rig import FFMPEG, MEDIA, PUBLIC, ROOT, WORK, User, average, check, done, flaws, goodbye, holes, lost, relay, running, section, seen, spawn, stop, twitch, wait

LOOKS = {'手機': average(MEDIA / 'stereo.ts'), 'OBS': average(MEDIA / 'blue.ts'), '離線卡': average(ROOT / 'cards/offline-landscape.mp4')}


def who(got):
    """這個顏色是哪一個畫面。"""
    return min(LOOKS, key=lambda k: max(abs(a - b) for a, b in zip(LOOKS[k], got, strict=True)))


def shown():
    """觀眾現在看到的是哪一個。"""
    return who(seen(f.key))


def program(streamid=None, phrase=None):
    """OBS 開始串流：把做好的畫面送回中繼站。"""
    to = f'srt://{PUBLIC}:8891?' + setup['push'].split('?', 1)[1] + '&pkt_size=1316'
    for old, new in (setup['push'].split('streamid=')[1].split('&')[0], streamid), (setup['push'].split('passphrase=')[1].split('&')[0], phrase):
        to = to.replace(old, new) if new else to
    return spawn(*FFMPEG, '-re', '-stream_loop', '-1', '-i', MEDIA / 'blue.ts', '-c', 'copy', '-f', 'mpegts', to)


def senders(where):
    """有誰正在送到這條路徑。"""
    return [c['id'] for c in relay('/v3/srt/conns/list')['items'] if c['path'] == f'{where}/{f.code}' and c['state'] == 'publish']


def state():
    return f.get('/api/me/state')


def same():
    """手機和 Twitch 都還是原來的連線。"""
    return f.conn() == c and f.on_twitch() == line


def change(what):
    """按一個按鈕，看觀眾的畫面停了幾格。回傳 (換成哪個畫面, 說明)。"""
    before, t = holes(f.key), time.time()
    f.do(what)
    took = time.time() - t
    time.sleep(7)
    return shown(), f'按下去 {took:.1f} 秒後完成，畫面停了 {(holes(f.key) - before) / 30:.1f} 秒'


running()
print('   ', '，'.join(f'{k} {v}' for k, v in LOOKS.items()))
f = User(tried=False)
setup = f.post('/api/me/obs', label='電腦', via=True)

section('兩把碼不能互換')
theirs, mine = setup['push'].split('streamid=')[1].split('&')[0], setup['push'].split('passphrase=')[1].split('&')[0]
wrong = {'電腦的碼不能冒充手機': program(theirs.replace('prog/', 'live/'), f.phrase), '手機的碼不能冒充電腦': program(f.streamid.replace('live/', 'prog/'), mine)}
time.sleep(8)                                                # MediaMTX 會先接起來，過幾秒才拒絕
for name, where in zip(wrong, ('live', 'prog'), strict=True):
    check(name, not senders(where) and wrong[name].poll() is not None)

section('先試播')
phone = f.phone()
check('手機連上了', wait(lambda: f.online('live')) is not None)
f.do('trial')
time.sleep(5)
check('只有手機的時候，還不能完成', f.call('POST', '/api/me/live', {'do': 'tried'})[0] == 409)
pc = program()
check('OBS 的畫面送回來，再送到 Twitch 的測試模式', wait(lambda: 'bandwidthtest=true' in twitch(f.key)[0]['query']) is not None)
time.sleep(6)
got = state()
check('網頁上看得到手機和 OBS 的速度', got['phone']['ok'] and got['prog']['ok'] and got['prog']['kbps'] > 1500 and shown() == 'OBS', f"手機 {got['phone']['kbps']}、OBS {got['prog']['kbps']} Kbps，觀眾看到的是{shown()}")
f.do('tried')
check('完成之後就停下來', wait(lambda: not f.on_twitch(), 10) is not None)
time.sleep(5)
check('OBS 還在送，也不會自動開播', not f.on_twitch() and state()['air'] == 'off')
stop(pc)
time.sleep(4)
f.key, old = f'{f.key}b', f.key                              # 換一把金鑰，這一場的錄影才會分開
f.post('/api/me/target', key=f.key)
check('換了金鑰，要再試播一次', not state()['tried'])
f.sql('UPDATE channels SET tried=3 WHERE user_id=?')

section('在電腦的 OBS 按「開始串流」')
c = f.conn()
check('只有手機在推的時候，不會開播', bool(c) and not f.on_twitch())
t = time.time()
pc = program()
ok = wait(f.on_twitch)
line = f.on_twitch()
check('自動開播', ok is not None and state()['state'] in ('ok', 'lost'), f'{time.time() - t:.1f} 秒，{state()["state"]}')
if not line:
    print(state())
    done()
time.sleep(6)
check('觀眾看到的是 OBS 的畫面', shown() == 'OBS' and same(), seen(f.key))
first = who(average(sorted((WORK / 'twitch/app' / f.key).glob('*.ts'))[0], how=('-frames:v', '1')))
check('一開播就是它，沒有先閃過別的畫面', first == 'OBS', first)

section('手機斷線：OBS 還在，直播繼續')
lost(phone)
gone = wait(lambda: state()['state'] == 'lost', 15)
time.sleep(28)
check('超過時間也不會下播，觀眾看到的還是 OBS', gone is not None and f.on_twitch() == line and shown() == 'OBS', f'{gone} 秒後說手機斷線')
phone = f.phone()
wait(lambda: f.online('live') and state()['state'] == 'ok')
c = f.conn()

section('電腦斷線')
t = time.time()
lost(pc)
card = wait(lambda: not f.online('out'), 20)
said = wait(lambda: state()['state'] == 'noprog', 10)
time.sleep(5)
left = state()['left']
check('觀眾看到離線卡，網頁說得出來，也有倒數', card is not None and said is not None and same() and shown() == '離線卡' and 0 < left < 25, f'{card} 秒後換成離線卡，再 {left} 秒會下播')
now, how = change('solo')
check('改用手機直播', now == '手機' and same() and state()['solo'] == 'via', how)
pc = program()
wait(lambda: f.online('prog'))
time.sleep(6)
check('電腦恢復之後，不會自己換過去', shown() == '手機' and same() and state()['prog']['ok'])
now, how = change('pc')
check('改回電腦的 OBS', now == 'OBS' and same() and state()['mode'] == 'via', how)
lost(pc)
wait(lambda: not f.online('out'), 20)
t = time.time()
pc = program()
back = wait(lambda: f.online('out'), 30)
time.sleep(6)
check('斷線之後 OBS 自己連回來，也會接上', back is not None and shown() == 'OBS' and same(), f'{back} 秒')

section('暫離（控制頁不在，由中繼站換成離線卡）')
mine = senders('prog')
now, how = change('away')
check('觀眾看不到', now == '離線卡' and same() and senders('prog') == mine and state()['state'] == 'away', how)
now, how = change('back')
check('回來', now == 'OBS' and same() and senders('prog') == mine, how)

section('在 OBS 按「停止串流」')
t = time.time()
stop(pc)
time.sleep(3)
check('狀態是等一下就下播', state()['state'] == 'ending', state()['state'])
wait(lambda: not f.on_twitch(), 40)
took = time.time() - t
check('自動下播，手機沒有斷', 7 < took < 16 and f.conn() == c, f'{took:.0f} 秒')

section('在網頁按「結束直播」，之後換直播方式')
pc = program()
check('再按一次開始，又會自動開播', wait(f.on_twitch) is not None)
time.sleep(4)
f.do('stop')
gone = wait(lambda: not f.on_twitch(), 10)
check('Twitch 知道是結束，不是斷線', gone is not None and goodbye(f.key) == 'stream unpublished', goodbye(f.key))
time.sleep(8)
check('OBS 還在送，也不會又播出去', gone is not None and not f.on_twitch() and bool(senders('prog')))
kept = []
for mode in 'relay', 'obs', 'via':
    f.post('/api/me/settings', mode=mode)
    time.sleep(2)
    kept.append(f.conn() == c and not f.on_twitch())
check('換直播方式，手機的連線都不會斷，也不會自己播出去', all(kept), kept)
stop(pc)
stop(phone)

section('觀眾收到的，從頭到尾')
n, bad = flaws(f)
check('影像和聲音每一格都是好的', n and not bad, f'{n} 個檔案，{len(bad)} 個錯誤 {bad[:3]}')
f.key = old
n, bad = flaws(f)
check('試播的那一段也是', n and not bad, f'{n} 個檔案，{len(bad)} 個錯誤 {bad[:3]}')
f.leave()
done()

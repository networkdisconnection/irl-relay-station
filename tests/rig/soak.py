"""三位使用者跟站長用同一條連線一直播，看會不會卡住、記憶體有沒有越用越多。參數是分鐘數。

舊版 MediaMTX（1.21.4 到 1.22.1）的 SRT 連線，每 71.6 分鐘可能卡住一次（issue 6698）。所以要播超過兩次 71.6 分鐘，
而且手機推上來、OBS 拉回去、中繼站送到 Twitch 三種都要看。站長自己直播的替身也一起看。
"""
import sys
import time

from rig import FFMPEG, PUBLIC, ROOT, WORK, User, check, done, lost, owner, must, offsets, relay, run, running, section, spawn, twitch, unfilled, wait

MINUTES = float(sys.argv[1]) if len(sys.argv) > 1 else 155
LONGEST = 5          # 最久可以幾秒沒有新的資料。測試機器自己偶爾會停一下


def lines():
    """現在有哪些連線：名稱 → (連線的 id, 到目前為止的位元組數)。"""
    now, here = {'站長的正式直播': (owner()['id'], owner()['bytesReceived'])}, relay('/v3/srt/conns/list')['items']
    for name, f in people.items():
        for c in here:
            if c['path'] == f'live/{f.code}' and c['state'] == 'publish':
                now[f'{name}的手機'] = c['id'], c['bytesReceived']
            elif c['path'] == f'live/{f.code}' and c['state'] == 'read' and not c['remoteAddr'].startswith('127.'):
                now[f'{name}的 OBS'] = c['id'], c['bytesSent']
        for c in twitch(f.key):
            now[f'{name}到 Twitch'] = c['id'], c['bytesReceived']
    return now


def memory():
    """每個容器用了幾 MB。"""
    out = must(run('docker', 'stats', '--no-stream', '--format', '{{.Name}} {{.MemUsage}}', 'irl-relay-app-1', 'irl-relay-mediamtx-1'))
    return {x.split()[0].split('-')[2]: float(x.split()[1].removesuffix('MiB')) for x in out.splitlines()}


def disk():
    """資料夾用了幾 MB：(資料本身, SQLite 的寫入紀錄)。寫入紀錄（-wal）每個資料庫長到約 4 MB 就從頭用，所以分開看。"""
    files = [(p.name.endswith('-wal'), p.stat().st_size / 1e6) for p in (ROOT / 'data').rglob('*') if p.is_file()]
    return sum(s for wal, s in files if not wal), sum(s for wal, s in files if wal)


def short():
    """每條推上來的連線，沒補回來的封包。"""
    return {'站長': unfilled(owner()), **{name: f.get('/api/me/state')['phone']['lost'] for name, f in people.items()}}


running()
people = {'第一位': User(), '第二位': User(), '第三位': User(obs=True)}          # 前兩位只用手機，第三位用電腦的 OBS
pull = people['第三位'].post('/api/me/obs', label='電腦')['pull']
phones = [f.phone('sync.ts' if name == '第一位' else 'big.ts') for name, f in people.items()]         # sync.ts 是單聲道、1.2 Mbps；big.ts 是 1080p、6.5 Mbps
wait(lambda: people['第三位'].online('live'))
obs = spawn(*FFMPEG, '-i', f'srt://{PUBLIC}:8891?' + pull.split('?', 1)[1], '-c', 'copy', '-f', 'null', '-')
wait(lambda: len(lines()) == 7)
time.sleep(30)

section(f'播 {MINUTES:g} 分鐘')
start, first, used, before, small = time.time(), lines(), memory(), short(), disk()
moved = {k: (start, v[1]) for k, v in first.items()}          # 上次有新資料的時間
pause, other, report, unread = dict.fromkeys(first, 0.0), dict.fromkeys(first, 0), start + 600, 0
while time.time() - start < MINUTES * 60:
    time.sleep(1)
    try:
        got, t = lines(), time.time()
    except (OSError, ValueError, KeyError, StopIteration, SystemExit) as e:          # 問不到狀態。真的停了的話，下面的秒數會一直變大
        got, t, unread = {}, time.time(), unread + 1
        print(f'   {(t - start) / 60:.1f} 分鐘：這一次沒問到（{e!r}）', flush=True)
    for name, (line, _) in first.items():
        new, size = got.get(name, ('', moved[name][1]))
        if new and new != line:
            other[name] += 1
            first[name], moved[name] = (new, size), (t, size)
        elif size != moved[name][1]:
            moved[name] = t, size
        pause[name] = max(pause[name], t - moved[name][0])
    if t > report:
        report += 600
        print(f'   {(t - start) / 60:.0f} 分鐘：最久的停頓 {max(pause.values()):.1f} 秒，記憶體', '，'.join(f'{k} {v:.0f} MB' for k, v in memory().items()), flush=True)

check('七條連線都看到了', len(first) == 7, '，'.join(first))
for name in first:
    check(f'{name}：從頭到尾同一條，沒有卡住', not other[name] and pause[name] < LONGEST, f'換了 {other[name]} 次，最久 {pause[name]:.1f} 秒沒有新資料')
check('每一秒都問得到狀態', unread < 5, f'{unread} 次沒問到')
missed, end = {k: v - before[k] for k, v in short().items()}, memory()
check('推上來的，幾乎沒有沒補回來的封包', max(missed.values()) < 100, '，'.join(f'{k} {v} 個' for k, v in missed.items()))
check('記憶體沒有越用越多', all(end[k] < used[k] + 40 for k in used), '，'.join(f'{k} {used[k]:.0f} → {end[k]:.0f} MB' for k in used))
data, journal = disk()
check('資料沒有越長越大', data < small[0] + 2 and journal < 4.5 * 4, f'資料 {small[0]:.1f} → {data:.1f} MB，四個資料庫的寫入紀錄 {small[1]:.1f} → {journal:.1f} MB（每個最多約 4 MB）')
clip = sorted((WORK / 'twitch/app' / people['第一位'].key).glob('*.ts'))[-2:][0]          # 最後 10 分鐘左右
gap = offsets(clip)
check('播到最後，Twitch 端的影音還是對齊的', len(gap) > 60 and max(map(abs, gap)) <= 40, f'{len(gap)} 個點，{min(gap, default=0)} 到 {max(gap, default=0)} 毫秒')
check('兩位只用手機的，狀態都是直播中', [people[k].state() for k in ('第一位', '第二位')] == ['ok', 'ok'])
obs.kill()
for phone, f in zip(phones, people.values()):
    lost(phone)
    f.leave()
done()

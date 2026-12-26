"""隔離規則沒有載入，就不能啟動；規則不見了，就要自己停下來。還有更新失敗時，不能把正在跑的服務停掉。"""
import time

from rig import APP, OUTSIDE, ROOT, User, check, ctl, done, lost, must, run, running, section, setting, wait

running()
LOAD = ('nft', '-D', 'WAN=pub0', '-f', ROOT / 'guard/guard.nft')


def state(service):
    return run('docker', 'inspect', '-f', '{{.State.Status}} {{.RestartCount}} {{.Id}}', f'irl-relay-{service}-1')[1].split()


def logs(service):
    return run('docker', 'compose', 'logs', '--no-log-prefix', service)[1]


section('規則不見了（執行中）')
must(run('docker', 'compose', 'up', '-d', '--force-recreate', '--wait', 'mediamtx', 'app', 'out', 'bond', 'roam'))      # 剛啟動的，下一次自我檢查在一分鐘後，ctl check 才來得及試完
f = User()
phone = f.phone()
wait(f.on_twitch)
before = {s: int(state(s)[1]) for s in ('mediamtx', 'app', 'out', 'bond', 'roam')}
must(run('nft', 'destroy', 'table', 'inet', 'irl_relay'))
t = time.time()
code, text = ctl('check')
check('ctl check 抓得到', code != 0 and '規則沒有載入' in text and '✗ app 連得到' in text and ':22 ' in text, text.replace('\n', '  ')[:300])
for s in before:
    check(f'{s} 自己停下來', wait(lambda: int(state(s)[1]) > before[s] or state(s)[0] != 'running', 150) is not None, f'{time.time() - t:.0f} 秒')
time.sleep(12)
check('一直沒有起來，手機推不上去', all('不啟動' in logs(s) for s in before) and not f.on_twitch())
lost(phone)

section('重開機：Docker 自己拉起容器，規則還沒載入')
must(run('docker', 'compose', 'up', '-d', '--force-recreate', *before))
time.sleep(12)
check('不會啟動', all('不啟動' in logs(s) for s in before))
must(run(*LOAD))
t = time.time()
ok = wait(lambda: '正常' in ctl('status')[1], 120)
check('規則載入之後，自己會起來', ok is not None, f'{time.time() - t:.0f} 秒')
phone = f.phone()
check('手機推得上去', wait(lambda: f.online('out'), 30) is not None)

section('規則載不進去')
code, text = run('nft', '-f', ROOT / 'guard/guard.nft')
check('沒有指定網卡：載不進去，原本的規則還在', code != 0 and run('nft', 'list', 'table', 'inet', 'irl_relay')[0] == 0)
setting(WAN_IF='')
ids = [state(s)[2] for s in before]
code, text = ctl('up')
check('ctl 停在這裡，不動正在跑的服務', code != 0 and '隔離規則載不進去' in text and [state(s)[2] for s in before] == ids, text[-60:])
setting(WAN_IF='pub0')

section('更新時拿不到映像')
setting(APP_IMAGE='irl-relay-app:nope')
line = f.conn()
for command in 'reset', 'up':
    code, text = ctl(command)
    check(f'./ctl {command} 停在這裡，正在跑的服務不受影響', code != 0 and '拿不到映像' in text and [state(s)[2] for s in before] == ids and f.conn() == line, text[-60:])
setting(APP_IMAGE=APP)

section('log 裡的 IP')
text = ''.join(logs(s) for s in before)
check('Docker 的 log 沒有 IP，也沒有推流碼', OUTSIDE not in text and f.secret not in text and f.phrase not in text and f.key not in text)
code, inside = run('docker', 'compose', 'exec', '-T', 'mediamtx', 'cat', '/logs/mediamtx.log')
check('MediaMTX 的 log 在記憶體裡，沒有推流碼和平台金鑰', OUTSIDE in inside and not any(x in inside for x in (f.secret, f.phrase, f.key)))
check('那個位置真的是記憶體', 'tmpfs' in run('docker', 'compose', 'exec', '-T', 'mediamtx', 'sh', '-c', 'mount | grep " /logs "')[1])
lost(phone)
f.leave()
done()

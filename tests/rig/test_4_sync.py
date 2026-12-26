"""送到 Twitch 的影音有沒有對齊（重連 4 次），還有轉聲音、app 用多少 CPU 和記憶體。"""
import os
import time

from rig import WORK, User, check, done, lost, must, offsets, run, running, wait

running()
f = User()
phone = f.phone('sync.ts')
wait(f.on_twitch)
time.sleep(8)
for _ in range(4):
    lost(phone)
    wait(lambda: not f.online('out'))
    time.sleep(1)
    phone = f.phone('sync.ts')
    wait(lambda: f.online('out'))
    time.sleep(7)
lost(phone)
time.sleep(1)
got = [x for file in sorted((WORK / 'twitch/app' / f.key).glob('*.ts')) for x in offsets(file)]
check('Twitch 端的影音誤差在 40 毫秒內', len(got) > 15 and max(map(abs, got)) <= 40, f'{len(got)} 個點，{min(got, default=0)} 到 {max(got, default=0)} 毫秒')

phone = f.phone('big.ts')
wait(lambda: f.online('out'))
time.sleep(3)
rows = must(run('docker', 'top', 'irl-relay-mediamtx-1', '-o', 'pid,args')).splitlines()
pid = [r.split()[0] for r in rows if ' ffmpeg -nostdin' in ' ' + r.split(None, 1)[1] and f.code in r][-1]


def cpu():
    a = open(f'/proc/{pid}/stat').read().rsplit(')', 1)[1].split()
    return (int(a[11]) + int(a[12])) / os.sysconf('SC_CLK_TCK')


c, t = cpu(), time.time()
time.sleep(12)
used, memory = (cpu() - c) / (time.time() - t) * 100, int(open(f'/proc/{pid}/statm').read().split()[1]) * 4 // 1024
check('轉聲音（1080p，6.5 Mbps）用得很少', used < 20 and memory < 120, f'單核 {used:.1f}%，記憶體 {memory} MB')
print('  ', must(run('docker', 'stats', '--no-stream', '--format', '{{.Name}} {{.CPUPerc}} {{.MemUsage}}', 'irl-relay-app-1', 'irl-relay-mediamtx-1')).replace('\n', '\n   '))
lost(phone)
f.leave()
done()

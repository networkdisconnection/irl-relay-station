"""兩台機器：每個頻道各指到一台。播超過一分鐘之後（DNS 快取已經過期，跟真的一樣），讓 hk1 整台沒有回應，
看多久切到 hk2，還有本來就在 hk2 的人有沒有受影響。參數是次數，每次約 3 分鐘。先跑過 tests/rig/up.sh（要用它的影片和 MediaMTX）。

切換用公開 repo 的 failover.py，程式不改，只換環境變數：FAILOVER 要指到它。
關鍵是搶在手機第一次重連（斷線後約 10 秒）之前改好 DNS，所以檢查間隔用 2 秒、逾時 1.5 秒（正式環境現在是 10 秒、4 秒）。
"""
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

if os.environ.get('IN_NS') != '1':              # 自己一個網路，不碰這台機器的
    os.execvpe('unshare', ['unshare', '-n', sys.executable, '-u', *sys.argv], {**os.environ, 'IN_NS': '1'})

HERE = Path(__file__).resolve().parent
VIDEO = HERE.parent / 'rig/media/stereo.ts'
MEDIAMTX = Path(os.environ.get('WORK', '/tmp/irl-rig')) / 'mediamtx'
HK1, HK2, PHONE, OBS = '127.0.0.2', '127.0.0.3', '127.0.0.1', '127.0.0.4'          # 手機和 OBS 各有自己的 DNS 快取
CONFIG = '''\
logLevel: info
logDestinations: [stdout]
readTimeout: 10s
api: true
apiAddress: {0}:9997
rtsp: false
rtmp: false
hls: false
webrtc: false
moq: false
srt: true
srtAddress: {0}:8891
paths:
  live/aaa111: {{overridePublisher: true}}
  live/bbb222: {{overridePublisher: true}}
'''
DEAD = '''table inet dead {{
	chain o {{
		type filter hook output priority 0
		ip daddr {0} drop
		ip saddr {0} drop
	}}
}}
'''


def nft(text):
    subprocess.run(['nft', '-f', '-'], input=text, text=True, check=True)


def wait(test, seconds):
    """等到 test() 成立，回傳那時候的時間；沒等到就回傳 None。"""
    end = time.time() + seconds
    while time.time() < end:
        try:
            if test():
                return time.time()
        except (OSError, ValueError, IndexError, KeyError):
            pass
        time.sleep(.1)
    return None


def publishing(node, channel):
    with urllib.request.urlopen(f'http://{node}:9997/v3/srt/conns/list', timeout=2) as r:
        return any(c['state'] == 'publish' and c['path'] == 'live/' + channel for c in json.load(r)['items'])


class Round:
    """測一次：全部重新架起來，測完收掉。"""

    def __init__(self):
        self.dir, self.jobs = Path(tempfile.mkdtemp(prefix='irl-nodes-')), []

    def start(self, *cmd, log='null', **env):
        with open(self.dir / log, 'ab') as out:
            self.jobs.append(subprocess.Popen([str(c) for c in cmd], cwd=HERE, stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True, env={**os.environ, **env}))

    def stop(self):
        for p in self.jobs:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            p.wait()
        nft('destroy table inet dead')

    def received(self, channel):
        """OBS 收到資料的每一個時間點。"""
        return [float(x) for x in (self.dir / channel).read_text().split()]

    def changed(self):
        """DNS 改成 hk2 的時間。"""
        t, _, address = (self.dir / 'cloudflare').read_text().splitlines()[-1].split()
        return float(t) if address == HK2 else None

    def set_up(self):
        for name in 'token', 'zone':
            (self.dir / name).write_text('z' * 32)
        self.start(sys.executable, '-I', '-u', 'cloudflare.py', log='cloudflare')
        for ip in PHONE, OBS:                    # 不指定空的 PID 檔，兩個同時啟動會搶
            self.start('dnsmasq', '-k', '-C', '/dev/null', '--pid-file=', '-p', '53', f'--listen-address={ip}', '--bind-interfaces', '--no-resolv', '--no-hosts',
                       '--server=127.0.0.1#5300', '--cache-size=1000')
        for ip in HK1, HK2:
            (self.dir / f'{ip}.yml').write_text(CONFIG.format(ip))
            self.start(MEDIAMTX, self.dir / f'{ip}.yml', log=f'{ip}.log')
            self.start(sys.executable, '-I', 'health.py', ip)
        time.sleep(1.5)
        self.start(sys.executable, '-I', '-B', '-u', os.environ['FAILOVER'], 'run', log='failover', CF_API='http://127.0.0.1:9000', INTERVAL='2', VPS_TIMEOUT='1.5',
                   RECORD='hk1.irl.test', VPS_IP=HK1, HOME_IP=HK2, VPS_HEALTH_URL=f'http://{HK1}:9100/health', HOME_HEALTH_URL=f'http://{HK2}:9100/health',
                   TOKEN_FILE=f'{self.dir}/token', ZONE_FILE=f'{self.dir}/zone', STATE_DIR=str(self.dir), STATUS_FILE=f'{self.dir}/status.json', no_proxy='*')
        for channel in 'aaa111', 'bbb222':
            self.start('unshare', '-m', './client.sh', 'phone', channel, PHONE, VIDEO, self.dir / f'phone-{channel}')
            self.start('unshare', '-m', './client.sh', 'obs', channel, OBS, VIDEO, self.dir / channel)
        return wait(lambda: publishing(HK1, 'aaa111') and publishing(HK2, 'bbb222') and self.received('aaa111') and self.received('bbb222'), 60)

    def test(self):
        if not self.set_up():
            print('   ✗ 一開始就沒連上：', (self.dir / 'failover').read_text()[-300:])
            return False
        time.sleep(random.uniform(64, 80))
        down = time.time()
        nft(DEAD.format(HK1))
        dns = wait(self.changed, 90)
        phone = wait(lambda: publishing(HK2, 'aaa111'), 120)
        obs = phone and wait(lambda: self.received('aaa111')[-1] > phone + .5, 90)
        time.sleep(2)
        times = [x for x in self.received('bbb222') if x > down - 3]
        gap = max((b - a for a, b in zip(times, times[1:])), default=99)
        ok = bool(dns and phone and obs) and phone - down < 90 and gap < 2

        def took(t):
            return f'{t - down:.0f} 秒' if t else '等不到'
        print('  ', '✓' if ok else '✗', f'改 DNS {took(self.changed() if dns else None)}，手機連上 hk2 {took(phone)}，OBS 又有畫面 {took(obs)}；本來就在 hk2 的人，最長的空檔 {gap:.1f} 秒', flush=True)
        return ok


def main():
    subprocess.run(['ip', 'link', 'set', 'lo', 'up'], check=True)
    bad = 0
    for _ in range(int(sys.argv[1]) if len(sys.argv) > 1 else 3):
        r = Round()
        try:
            ok = r.test()
        finally:
            r.stop()
        bad += not ok
        if ok:
            shutil.rmtree(r.dir)
        else:
            print('   紀錄在', r.dir)
    print('全部通過' if not bad else f'沒過 {bad} 次')
    return bool(bad)


if __name__ == '__main__':
    sys.exit(main())

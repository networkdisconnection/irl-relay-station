"""使用者的電腦：真的 OBS，跟使用者裝的同一版。test_7 和 test_9 共用。

OBS 在外面的網路，用一般使用者、軟體繪圖，跑在假的螢幕上。先跑 up.sh，再裝好 OBS（tests/ci.sh 的 real_obs）。
正式環境的 HTTPS 由 Cloudflare 和 Tunnel 提供，這裡用 Web 代替：解開 TLS 之後，原封不動送到 app。
"""
import asyncio
import json
import os
import re
import shutil
import signal
import socket
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from rig import EXT, FFMPEG, PUBLIC, ROOT, WORK, address, must, run, spawn, wait

FRONT, HOME, USER, SCREEN = '198.51.100.78', WORK / 'obs', 65534, ':7'
SHOTS = Path(os.environ.get('CI_OUT', WORK)) / 'shots'
CONF = HOME / '.config/obs-studio'
PROFILE = CONF / 'basic/profiles/test'
GRAY = range(110, 145)                                       # 手機送的是一片灰
SRT = '/opt/srt/usr/lib/x86_64-linux-gnu'                    # 跟 Windows、Mac 的 OBS 同一版的 libsrt（tests/ci.sh 的 old_srt）


class Web:
    """https://live.irl.test。down() 之後就像 Cloudflare 連不到這台機器。"""

    def __init__(self):
        self.app, self.loop = address('app'), asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        self.tls.load_cert_chain(HOME / 'web.crt', HOME / 'web.key')

    def _do(self, job):
        return asyncio.run_coroutine_threadsafe(job, self.loop).result(20)

    def up(self):
        def listen():                                        # namespace 是跟著執行緒的，所以另外開一條
            with open('/var/run/netns/ext') as f:
                os.setns(f.fileno(), os.CLONE_NEWNET)
            return socket.create_server((FRONT, 443))
        with ThreadPoolExecutor(1) as pool:
            sock = pool.submit(listen).result()

        async def go():
            self.server = await asyncio.start_server(self._one, sock=sock, ssl=self.tls)
        self._do(go())

    def down(self):
        async def go():
            self.server.close()
            self.server.close_clients()
        self._do(go())

    async def _one(self, r, w):
        async def pipe(a, b):
            try:
                while data := await a.read(65536):
                    b.write(data)
                    await b.drain()
            except OSError:
                pass
            finally:
                b.close()
        try:
            back, to = await asyncio.open_connection(self.app, 8000)
        except OSError:
            return w.close()
        await asyncio.gather(pipe(r, to), pipe(back, w))


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


class Obs:
    """使用者的電腦。"""

    def __init__(self, f, setup):
        text = (ROOT / 'app/web/site/obs-template.json').read_text().replace('"{{LEVEL}}"', str(setup['level']))
        for k, v in {'SITE': 'https://live.irl.test', 'PULL': setup['pull'], 'AGENT': setup['agent'].split('#')[1], 'OVERLAY': setup['overlay'].split('#')[1]}.items():
            text = text.replace('{{%s}}' % k, json.dumps(v)[1:-1])
        self.name = json.loads(text)['name']
        write(CONF / 'basic/scenes/irl-obs.json', text)
        write(CONF / 'global.ini', f'[General]\nLastVersion={33 << 24 | 3}\nBrowserHWAccel=false\n')
        write(CONF / 'user.ini', f'[General]\nFirstRun=true\n[Basic]\nProfile=test\nProfileDir=test\nSceneCollection={self.name}\nSceneCollectionFile=irl-obs\n')
        if setup['push']:                                    # 送回中繼站：照懶人包的設定，只有解析度和位元率比較低，這台機器才跑得動
            to, key, output = setup['push'], '', '[Output]\nMode=Advanced\nRetryDelay=30\n[AdvOut]\nTrackIndex=1\nEncoder=obs_x264\nTrack1Bitrate=160\n'
            write(PROFILE / 'streamEncoder.json', json.dumps({'rate_control': 'CBR', 'bitrate': 1500, 'keyint_sec': 2, 'tune': 'zerolatency', 'preset': 'ultrafast'}))
        else:
            to, key, output = 'rtmps://ingest.irl.test:443/app', f.key, '[Output]\nMode=Simple\n[SimpleOutput]\nVBitrate=1500\nStreamEncoder=x264\nPreset=ultrafast\nUseAdvanced=true\nx264Settings=keyint=30\n'
        write(PROFILE / 'basic.ini', f'[General]\nName=test\n{output}[Video]\nBaseCX=1920\nBaseCY=1080\nOutputCX=640\nOutputCY=360\nFPSCommon=30\n[Audio]\nSampleRate=48000\n')
        self.aim(to, key)
        host = setup['pull'].split('//')[1].split(':')[0]
        write(HOME / 'hosts', f'127.0.0.1 localhost {socket.gethostname()}\n{PUBLIC} {host}\n{FRONT} live.irl.test\n198.51.100.77 ingest.irl.test\n')
        (HOME / 'run').mkdir(mode=0o700, exist_ok=True)
        must(run('chown', '-R', f'{USER}:{USER}', HOME))
        self.p = None

    def aim(self, server, key=''):
        """OBS 的「設定 → 串流」。下次打開才會用。"""
        write(PROFILE / 'service.json', json.dumps({'type': 'rtmp_custom', 'settings': {'server': server, 'key': key}}))

    def start(self, *args):
        """打開 OBS。加上 --startstreaming，就跟人打開之後按「開始串流」一樣。"""
        logs = len(list((CONF / 'logs').glob('*.txt')))
        # 自己的 /etc/hosts、DNS 和憑證，離開就沒了
        inside = (f'mount --bind {HOME}/hosts /etc/hosts && mount --bind {WORK}/resolv.conf "$(readlink -f /etc/resolv.conf)" && mount -t tmpfs tmpfs /etc/ssl/certs && '
                  f'cp {WORK}/twitch.crt /etc/ssl/certs/twitch.pem && exec setpriv --reuid={USER} --regid={USER} --clear-groups env -i HOME={HOME} XDG_RUNTIME_DIR={HOME}/run '
                  f'DISPLAY={SCREEN} LANG=C.UTF-8 PATH=/usr/local/bin:/usr/bin:/bin LD_LIBRARY_PATH={SRT} LIBGL_ALWAYS_SOFTWARE=1 obs --multi --disable-missing-files-check --profile test --collection "{self.name}" {" ".join(args)}')
        self.p = spawn('unshare', '-m', 'sh', '-c', inside)
        up = wait(lambda: len(list((CONF / 'logs').glob('*.txt'))) > logs and 'witched to scene' in self.log(), 90)
        must((0, '') if up is not None else (1, 'OBS 沒有起來：' + self.log()[-3000:]))

    def quit(self):
        """正常關掉。硬砍的話，下次開會先跳出「上次沒有正常關閉」的視窗。"""
        os.killpg(self.p.pid, signal.SIGTERM)
        self.p.wait(30)

    def crash(self):
        """當掉。它自己當掉的話，把還留著的瀏覽器收乾淨。"""
        try:
            os.killpg(self.p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.p.wait(30)
        shutil.rmtree(CONF / '.sentinel', ignore_errors=True)    # 沒有人可以按「上次沒有正常關閉」的視窗

    def srt(self):
        """正在跑的這個 OBS 載入了哪些 libsrt。"""
        return sorted(set(re.findall(r'libsrt\S*', Path(f'/proc/{self.p.pid}/maps').read_text())))

    def log(self):
        files = sorted((CONF / 'logs').glob('*.txt'), key=lambda f: f.stat().st_mtime)
        return files[-1].read_text(errors='replace') if files else ''

    def scene(self):
        """OBS 自己記的，連不到中繼站時也看得到。"""
        return (re.findall(r"witched to scene '(.+?)'", self.log()) or [''])[-1]


def cable(plugged, web=True):
    """插上或拔掉電腦的網路線。web：拔掉的時候網站還連得到，只有串流不通。手機在同一個網路，不受影響。"""
    run(*EXT, 'nft', 'delete', 'table', 'inet', 'desk')
    if not plugged:
        what = 'udp dport 8891' if web else ''
        must(run(*EXT, 'nft', f'table inet desk {{ chain out {{ type filter hook output priority 0; meta skuid {USER} {what} drop; }}; }}'))


def window(name):
    """OBS 的視窗現在長什麼樣子。給人看的。"""
    run(*EXT, *FFMPEG, '-y', '-f', 'x11grab', '-video_size', '1600x900', '-i', SCREEN, '-frames:v', '1', SHOTS / f'obs-{name}.png')


class Viewer:
    """觀眾看到的：Twitch 的替身錄下來的。"""

    def __init__(self, f, obs):
        self.f, self.obs = f, obs

    def tape(self):
        return max((WORK / f'twitch/app/{self.f.key}').glob('*.ts'), key=lambda x: x.stat().st_mtime)

    def newest(self, out, *how):
        out.unlink(missing_ok=True)
        run(*FFMPEG, '-y', '-sseof', '-3', '-i', self.tape(), *how, out)

    def keep(self, name):
        """現在看到的，存一張圖。給人看的。"""
        self.newest(SHOTS / f'viewer-{name}.png', '-t', '2.5', '-update', '1')      # 最後一格可能還沒寫完，拿半秒前的

    def spot(self):
        """現在看到的：(中間的亮度, 左上角最暗的地方)。"""
        out = WORK / 'spot.gray'
        self.newest(out, '-vf', 'scale=64:36,format=gray', '-f', 'rawvideo')
        raw = out.read_bytes()[-64 * 36:]                   # 最後一格
        return raw[64 * 18 + 32], min(raw[64 * y + x] for y in range(1, 4) for x in range(2, 12))

    def picture(self):
        """看得到手機的畫面。"""
        return self.spot()[0] in GRAY

    def black(self):
        """錄下來的畫面裡，正中間全黑的時段：[(第幾秒, 幾秒, 那時候的場景)]。整頁的畫面是很深的灰，不算；角落有浮層，所以只看中間。"""
        film, out = self.tape(), []
        text = must(run(*FFMPEG[:-2], '-loglevel', 'info', '-i', film, '-vf', 'crop=iw/2:ih/2,blackdetect=d=0.06:pix_th=0.02:pic_th=0.999', '-an', '-f', 'null', '-'))
        began = datetime.strptime(film.stem, '%Y%m%d-%H%M%S-%f')
        scenes = [(datetime.combine(began, datetime.strptime(at, '%H:%M:%S.%f').time()), name) for at, name in re.findall(r"(?m)^([\d:.]+): .*witched to scene '(.+?)'", self.obs.log())]
        for a, d in re.findall(r'black_start:([\d.]+) .*?black_duration:([\d.]+)', text):
            at = began + timedelta(seconds=float(a) + .5)
            out.append((round(float(a), 1), round(float(d), 1), ([name for t, name in scenes if t <= at] or [''])[-1]))
        return out


def desk():
    """準備好憑證、網站的入口和螢幕。回傳網站的入口。"""
    SHOTS.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(HOME, ignore_errors=True)
    (HOME / '.pki/nssdb').mkdir(parents=True)
    run(*EXT, 'ip', 'addr', 'add', f'{FRONT}/32', 'dev', 'lo')
    new = ('-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256', '-nodes', '-days', '2')
    must(run('openssl', 'req', '-x509', *new, '-subj', '/CN=irl test ca', '-keyout', HOME / 'ca.key', '-out', HOME / 'ca.crt'))
    must(run('openssl', 'req', '-x509', *new, '-CA', HOME / 'ca.crt', '-CAkey', HOME / 'ca.key', '-subj', '/CN=live.irl.test', '-addext', 'subjectAltName=DNS:live.irl.test',
             '-addext', 'basicConstraints=critical,CA:FALSE', '-keyout', HOME / 'web.key', '-out', HOME / 'web.crt'))
    db = f'sql:{HOME}/.pki/nssdb'
    must(run('certutil', '-d', db, '-N', '--empty-password'))
    must(run('certutil', '-d', db, '-A', '-t', 'C,,', '-n', 'irl', '-i', HOME / 'ca.crt'))
    Path('/tmp/.X11-unix').mkdir(exist_ok=True)
    Path('/tmp/.X11-unix').chmod(0o1777)
    spawn('setpriv', f'--reuid={USER}', f'--regid={USER}', '--clear-groups', 'Xvfb', SCREEN, '-ac', '-screen', '0', '1600x900x24', '-nolisten', 'tcp')
    time.sleep(2)
    web = Web()
    web.up()
    return web

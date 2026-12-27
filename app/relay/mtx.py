"""MediaMTX：讀狀態、踢線、依資料庫產生設定檔。

設定檔只由這裡產生，不手改，也不用 API 改：API 改的東西不會寫進檔案，下次重載就消失。
MediaMTX 的 API 會回傳平台金鑰和 RTMPS 推流碼的明文，所以這裡只挑出需要的欄位，原文絕對不往外傳。
"""
import asyncio
import logging
import os
import re
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import aiohttp

from .cards import Cards
from .crypt import digest, mtx_hash
from .store import now

log = logging.getLogger('mtx')
SAFE = re.compile(r'[A-Za-z0-9_-]{1,128}')


@dataclass(slots=True)
class Conn:
    """一條連線。沒有 IP，也沒有 query（那裡面可能有推流碼）。"""
    kind: str          # srt 或 rtmps
    id: str
    state: str         # publish、read、idle
    path: str
    user: str          # 用哪一把碼連的
    local: bool        # 容器自己的轉聲音程式
    rx: int
    tx: int
    rtt: float | None = None
    packets: tuple | None = None   # 到現在為止的封包：(缺過幾個, 重送之後補上幾個, 收到幾個)。RTMPS 沒有
    resent: float | None = None    # 往 OBS 重傳的比例，百分比
    nets: list | None = None       # 聚合的手機：每個網路現在的 kbps。None＝沒有用聚合
    wait: float | None = None      # 延遲目標（SRT 的 latency），毫秒。用的是兩邊之中比較大的，中繼站這邊只有 120，所以就是手機或 OBS 的設定
    moves: int = 0                 # 連到一半換過幾次連接埠，都由 roam 接住了


class Api:
    def __init__(self, conf, vault):
        self._base, self._bond, self._roam, self._rtmps = conf.mtx_api, conf.bond_api, conf.roam_api, conf.rtmps_open
        self._auth = aiohttp.BasicAuth('api', vault.derive('api'))
        self._http, self._nets, self._moves, self.bond = None, {}, {}, ''        # bond：聚合的那個容器在哪個位址。從它連過來的，就是同時用兩個網路的手機

    async def _call(self, method, path):
        return await self._ask(method, self._base + path, auth=self._auth)

    async def _ask(self, method, url, **more):
        if self._http is None:
            self._http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3))
        async with self._http.request(method, url, **more) as r:
            if r.status == 404:
                return None
            r.raise_for_status()
            return await r.json(content_type=None)

    async def close(self):
        if self._http:
            await self._http.close()

    async def bonded(self):
        """聚合的手機，每個網路各送多少。另外問，conns() 不用等它：bond 沒有回應的話，只是畫面上看不到用了幾個網路。"""
        told = await self._ask('GET', self._bond) or {}
        self._nets, self.bond = told.get('nets') or {}, told.get('me') or ''

    async def roamed(self):
        """哪些連線中間換過連接埠。也是另外問：roam 沒有回應的話，只是畫面上看不到換過幾次。"""
        self._moves = (await self._ask('GET', self._roam) or {}).get('moves') or {}

    async def conns(self):
        out = []
        for kind in ('srt', 'rtmps') if self._rtmps else ('srt',):
            for x in (await self._call('GET', f'/v3/{kind}/conns/list?itemsPerPage=1000') or {}).get('items') or []:       # 沒有寫的話，一次只給 100 條
                sent = x.get('packetsSent') or 0
                # packetsReceivedDrop 不是「沒補回來的」：它數的是重複的和太晚到的，訊號差時有好幾百個，其實都補回來了
                gaps, again, useless, got = (x.get(f'packetsReceived{k}') or 0 for k in ('Loss', 'Retrans', 'Drop', 'Unique'))
                out.append(Conn(
                    kind, x['id'], x.get('state', ''), x.get('path') or '', x.get('user') or '',
                    (x.get('remoteAddr') or '').startswith('127.'),
                    x.get('bytesReceived') or 0, x.get('bytesSent') or 0,
                    x.get('msRTT'), (gaps, again - useless, got) if kind == 'srt' else None,
                    100 * (x.get('packetsRetrans') or 0) / sent if sent else None, self._nets.get(x.get('remoteAddr')),
                    x.get('msReceiveTsbPdDelay'), self._moves.get(x.get('remoteAddr'), 0)))
        return out

    async def tracks(self, path):
        """畫面和聲音的格式，例如 {'H264': (1920, 1080), 'MPEG-4 Audio': None}。沒有在線上就是 None。"""
        x = await self._call('GET', f'/v3/paths/get/{path}')
        if not x or not x.get('online'):
            return None
        out = {}
        for t in x.get('tracks2') or []:
            p = t.get('codecProps') or {}
            out[t.get('codec', '')] = (p['width'], p['height']) if p.get('width') and p.get('height') else None
        return out

    async def forward(self, path):
        """轉推的狀態：(idle、forwarding、error, 送出的位元組)。錯誤訊息裡可能有金鑰，不往外傳。"""
        x = await self._call('GET', f'/v3/paths/forward-dests/list?path={path}')
        for d in (x or {}).get('items') or []:
            return d.get('state', ''), d.get('outboundBytes') or 0
        return None

    async def alive(self):
        return await self._call('GET', '/v3/paths/list') is not None

    async def version_live(self, ver):
        return await self._call('GET', f'/v3/config/paths/get/cfg/{ver}') is not None

    async def kick(self, wanted):
        """踢掉符合條件的連線，回傳踢了幾條。"""
        n = 0
        for c in await self.conns():
            if wanted(c):
                await self._call('POST', f'/v3/{c.kind}/conns/kick/{c.id}')
                n += 1
        return n


def _safe(text):
    """放進設定檔的每一個值都先檢查。格式不對就不產生，不去猜要怎麼跳脫。"""
    if not SAFE.fullmatch(text):
        raise ValueError('有不能放進設定檔的字元')
    return text


def render(conf, store, vault, ver, cards=()):
    """依資料庫產生整份設定檔。cards：有誰用自己的「馬上回來」圖片，影片在哪裡。"""
    core = store.core
    api_pass, inner = vault.derive('api'), vault.derive('inner')
    out = f"""\
logLevel: info
logDestinations: [file]
logFile: /logs/mediamtx.log
readTimeout: 10s
api: true
apiAddress: :9997
rtsp: false
hls: false
webrtc: false
moq: false
srt: true
srtAddress: :8890
"""
    if conf.rtmps_open and conf.cert:
        crt, key = conf.cert
        out += f'rtmp: true\nrtmpEncryption: strict\nrtmpsAddress: :1936\nrtmpServerCert: {crt}\nrtmpServerKey: {key}\n'
    else:
        out += 'rtmp: false\n'

    def user(name, pass_hash, action, *paths, inside=False):
        ips = '    ips: ["127.0.0.1"]\n' if inside else ''
        can = ', '.join(f'{{action: {action}, path: {p}}}' for p in paths) or f'{{action: {action}}}'
        return f'  - user: {mtx_hash(digest(name))}\n    pass: {mtx_hash(pass_hash)}\n{ips}    permissions: [{can}]\n'

    # 一定要自己列，才會蓋掉預設的「任何人都可以」
    users = 'authMethod: internal\nauthInternalUsers:\n' + user('api', digest(api_pass), 'api')
    paths = f'paths:\n  cfg/{int(ver)}:\n'      # 版本記號：讀得到它，代表這一版生效了。沒有人有權限用
    channels = [] if store.get('paused') == '1' else core.all(
        "SELECT c.* FROM channels c JOIN users u ON u.id=c.user_id WHERE u.state='active' AND c.barred IS NULL ORDER BY c.user_id")
    for ch in channels:
        uid, code = ch['user_id'], _safe(ch['code'])
        live, prog, fixed = f'live/{code}', f'prog/{code}', f'out/{code}'
        back = ch['mode'] == 'via' or ch['solo'] == 2          # 電腦的 OBS 會把做好的畫面送回來
        for k in () if ch['shut'] else core.all("SELECT kind,name,hash,bundle FROM keys WHERE user_id=? AND kind IN ('publish','read') AND revoked_at IS NULL ORDER BY id", uid):
            if k['kind'] == 'publish' and k['bundle']:         # 電腦那一把：只能送到 prog，不能冒充手機
                users += user(k['name'], k['hash'], 'publish', prog) if back else ''
            else:
                users += user(k['name'], k['hash'], k['kind'], live)
        users += user(f'r-{code}', digest(inner), 'read', *([live, prog] if back else [live]), inside=True)
        if not ch['away']:                       # 暫離：轉聲音的程式都不准寫，觀眾只看得到離線卡
            writer = f"{'b' if ch['mode'] == 'via' else 'w'}-{code}"             # out 一次只准一個寫：b＝OBS 的畫面，w＝手機的畫面
            users += f'# on {writer}\n' + user(writer, digest(inner), 'publish', fixed, inside=True)       # 這一行記號是給 norm.sh 看的
        pub, read = _safe(vault.open(ch['pub_pass'], f'{uid}:pub')), _safe(vault.open(ch['read_pass'], f'{uid}:read'))
        paths += f"""\
  {live}:
    overridePublisher: true
    maxReaders: 3
    srtPublishPassphrase: {pub}
    srtReadPassphrase: {read}
    runOnAvailable: /scripts/norm.sh {live} r-{code} w-{code} {inner} {read}
    runOnAvailableRestart: true
"""
        # live 的內容，不管用哪一種方式播都要一樣：只要有一個字不同，MediaMTX 就會斷開正在推的手機
        if back:
            paths += f"""\
  {prog}:
    overridePublisher: true
    maxReaders: 2
    srtPublishPassphrase: {read}
    srtReadPassphrase: {read}
    runOnAvailable: /scripts/norm.sh {prog} r-{code} b-{code} {inner} {read}
    runOnAvailableRestart: true
"""
        paths += f"""\
  {fixed}:
    overridePublisher: true
    alwaysAvailable: true
    alwaysAvailableFile: {cards[uid] if uid in cards else f"/cards/offline-{ch['card']}.mp4"}
"""
        target = core.one("SELECT secret FROM targets WHERE user_id=? AND platform='twitch'", uid)
        # forward 一加上去，就算手機沒連，離線卡也會馬上送到 Twitch。所以只有正在播的頻道才寫；由 OBS 自己送 Twitch 的不用寫
        if ch['air'] != 'off' and ch['mode'] != 'obs' and target:
            key = _safe(vault.open(target['secret'], f'{uid}:twitch'))
            test = '?bandwidthtest=true' if ch['air'] == 'trial' else ''
            paths += f'    forward:\n      - dest: "{conf.out}{urlsplit(conf.ingest).path}#{key}{test}"\n'      # 先到 out，下播時才會正式結束
    return out + users + paths


class NotApplied(Exception):
    """新的設定沒有生效。資料庫裡已經是新的，會一直重試。"""


class Applier:
    """換設定檔。一次只做一個；等的時候又有新的變更，就一起做掉。"""

    GAP = 2.0          # MediaMTX 會忽略上次重載後 1 秒內的檔案變更，而且不會補做
    RETRY = 5.0

    def __init__(self, conf, store, vault, api):
        self._conf, self._store, self._vault, self._api, self.cards = conf, store, vault, api, Cards(conf, store)
        self._file = conf.mtx / 'mediamtx.yml'
        self._waiting, self._again = [], False
        self._wake = asyncio.Event()
        self._last = -1e9
        if self._file.exists():      # 程式剛重開：上一次換檔可能才過不久
            self._last = time.monotonic() - max(0, time.time() - self._file.stat().st_mtime)
        self.ok = None

    async def apply(self):
        """資料庫改好之後呼叫。回來就代表 MediaMTX 已經照新的設定在跑；沒生效會丟 NotApplied。"""
        done = asyncio.get_running_loop().create_future()
        self._waiting.append(done)
        self._wake.set()
        await done

    def poke(self):
        """資料庫改了，但不用等它生效。"""
        self._again = True
        self._wake.set()

    async def run(self):
        while True:
            await self._wake.wait()
            self._wake.clear()
            while self._waiting or self._again:
                # 先等夠間隔再讀資料庫，等的這段時間裡的變更才會一起進去
                await asyncio.sleep(max(0, self._last + self.GAP - time.monotonic()))
                batch, self._waiting, self._again = self._waiting, [], False
                try:
                    await self._once()
                    self.ok = True
                except Exception as e:
                    log.error('設定檔沒有換上去：%s', e if isinstance(e, NotApplied) else type(e).__name__)
                    self.ok, self._again = False, True      # 沒有人在等，也要繼續試到生效為止
                for done in batch:
                    if not done.done():
                        done.set_result(None) if self.ok else done.set_exception(NotApplied())
                if not self.ok:
                    await asyncio.sleep(self.RETRY)

    def next_version(self):
        core = self._store.core
        ver = core.run('INSERT INTO config_versions(at) VALUES(?)', now()).lastrowid
        core.run('DELETE FROM config_versions WHERE ver<=?', ver - 500)
        return ver

    def write(self, ver):
        """只寫檔，不等 MediaMTX。第一次安裝、還原備份時，它還沒啟動。"""
        new = self._prepare(ver)
        os.replace(new, self._file)
        self._last = time.monotonic()

    def _prepare(self, ver):
        new = self._file.with_name('mediamtx.yml.new')
        text = render(self._conf, self._store, self._vault, ver, self.cards.place())
        fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        return new

    def tidy(self):
        self.cards.tidy(self.ok)

    async def _once(self):
        ver = self.next_version()
        new = self._prepare(ver)
        await validate(new)
        for attempt in (1, 2):
            os.replace(new, self._file)
            self._last = time.monotonic()
            if await self._seen(ver):
                self._store.core.run('UPDATE config_versions SET ok=1 WHERE ver=?', ver)
                return
            if attempt == 1:                 # 檔案換了但沒生效：再寫一次
                await asyncio.sleep(self.GAP)
                new = self._prepare(ver)
        self._store.core.run('UPDATE config_versions SET ok=0 WHERE ver=?', ver)
        raise NotApplied('換了檔案，但 5 秒內沒有生效')

    async def _seen(self, ver):
        until = time.monotonic() + 5
        while time.monotonic() < until:
            try:
                if await self._api.version_live(ver):
                    return True
            except (aiohttp.ClientError, TimeoutError):
                pass
            await asyncio.sleep(.05)
        return False


async def validate(path):
    """寫壞的設定檔一換上去，MediaMTX 會直接結束，全部人斷線，所以先用同一版的程式檢查。"""
    p = await asyncio.create_subprocess_exec(
        'mediamtx', f'--validate-conf={path}', stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        text, _ = await asyncio.wait_for(p.communicate(), 10)
    except TimeoutError:
        p.kill()
        raise NotApplied('檢查設定檔超過 10 秒') from None
    if p.returncode:
        # 錯誤訊息可能帶到設定檔的內容，長的英數字一律遮掉
        raise NotApplied('設定檔不合法，沒有換：' + re.sub(r'[A-Za-z0-9+/=_-]{12,}', '…', text.decode(errors='replace'))[-300:])

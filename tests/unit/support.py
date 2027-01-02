"""單元測試共用的東西：假的時鐘、假的 MediaMTX、假的 OBS、假的瀏覽器。在 app 的映像裡跑。"""
import asyncio
import base64
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import ClientSession, DummyCookieJar, WSServerHandshakeError, web

sys.path[:0] = [os.environ.get('APP', '/srv')]
from post import PostOffice, certificate  # noqa: E402
from relay import accounts, cards, chat, devices, engine, keeper, live, mail, mtx, obs, place, store, weather  # noqa: E402
from relay import web as website  # noqa: E402
from relay.accounts import Accounts  # noqa: E402
from relay.admin import Access, Admin  # noqa: E402
from relay.conf import Conf  # noqa: E402
from relay.crypt import Passwords, Vault, mtx_hash  # noqa: E402
from relay.engine import Engine  # noqa: E402
from relay.extras import Extras  # noqa: E402
from relay.mtx import Applier, Conn  # noqa: E402
from relay.store import Store  # noqa: E402
from relay.web import PAGES, Files, Proxies, Site, runner  # noqa: E402

PASSWORD = 'correct horse battery'
KEY = 'live_123456789_AbCdEfGhIjKlMnOpQrStUv'        # 假的。gitleaks:allow
MAIL_TOKEN = 'FAKEMAILTOKEN234'                      # 假的。gitleaks:allow
GOOD = {'H264': (1920, 1080), 'MPEG-4 Audio': None}


class FakeApi:
    """MediaMTX 的替身：連線清單由測試決定。"""

    def __init__(self):
        self.list, self.kicked, self.track, self.sent, self.up, self.bond = [], [], {}, {}, True, '172.31.77.6'

    async def conns(self):
        if not self.up:
            raise ConnectionError
        return list(self.list)

    async def bonded(self):
        pass

    async def roamed(self):
        pass

    async def tracks(self, path):
        return self.track.get(path)

    async def forward(self, path):
        return self.sent.get(path)

    async def alive(self):
        if not self.up:
            raise ConnectionError
        return True

    async def version_live(self, ver):
        return self.up

    async def kick(self, wanted):
        hit = [c for c in self.list if wanted(c)]
        self.kicked += hit
        self.list = [c for c in self.list if c not in hit]
        return len(hit)

    async def close(self):
        pass


class Phone:
    """一支假的手機：每過一秒就送出 kbps 的資料。"""
    count = 0

    def __init__(self, world, user, kbps=5000, kind='srt', tracks=GOOD):
        self.world, self.path, self.name, self.kbps, self.kind = world, f"live/{user.code}", user.device, kbps, kind
        self.rx, self.nets, self.moves, self.wait = 0, None, 0, None
        self.rtt = 40.0
        world.api.track[self.path] = tracks
        self.connect()

    def connect(self):
        Phone.count += 1
        self.id = f'conn-{Phone.count}'
        self.rx = 0
        self.world.phones.append(self)

    def vanish(self):
        self.world.phones.remove(self)

    def second(self):
        self.rx += self.kbps * 125

    def conn(self):
        srt, n = self.kind == 'srt', self.rx // 1316
        return Conn(self.kind, self.id, 'publish', self.path, self.name, False, self.rx, 0,
                    self.rtt if srt else None, (n // 200, n // 200, n) if srt else None, nets=self.nets, moves=self.moves, wait=self.wait if srt else None)


class Browser:
    """像瀏覽器一樣帶 cookie、Origin、CSRF。每一樣都可以故意弄錯。"""

    def __init__(self, world, origin='https://live.irl.test', port=None):
        self.world, self.origin, self.port = world, origin, port or world.port
        self.host = origin.removeprefix('https://')
        self.cookie, self.csrf, self.seen = None, '', []

    async def call(self, method, path, data=None, **headers):
        h = {'Host': self.host, 'Origin': self.origin, 'X-CSRF': self.csrf, **{k.replace('_', '-'): v for k, v in headers.items()}}
        if self.cookie:
            h['Cookie'] = f'__Host-sid={self.cookie}'
        h = {k: v for k, v in h.items() if v is not None}
        async with self.world.http.request(method, f'http://127.0.0.1:{self.port}{path}', json=data, headers=h) as r:
            text = await r.text()
            self.seen.append((path, text))
            if '__Host-sid' in r.cookies:
                self.cookie = r.cookies['__Host-sid'].value
            self.headers = r.headers
            try:
                return r.status, await r.json(content_type=None)
            except ValueError:
                return r.status, text

    async def get(self, path, **h):
        return await self.call('GET', path, **h)

    async def post(self, path, h=None, **data):
        return await self.call('POST', path, data, **(h or {}))

    async def ws(self, path='/ws', origin=None):
        """打開 WebSocket，回傳 (連線, 第一則訊息)；被拒絕時回傳 (None, HTTP 狀態碼)。"""
        h = {'Host': self.host, 'Origin': origin or self.origin, **({'Cookie': f'__Host-sid={self.cookie}'} if self.cookie else {})}
        try:
            ws = await self.world.http.ws_connect(f'http://127.0.0.1:{self.port}{path}', headers=h)
        except WSServerHandshakeError as e:
            return None, e.status
        self.world.addAsyncCleanup(ws.close)
        return ws, await ws.receive_json(timeout=5)

    async def me(self):
        status, data = await self.get('/api/me')
        self.csrf = data.get('csrf', '')
        return data


class User(Browser):
    """一位完成設定的使用者。"""
    code = device = secret = uid = None


class FakeObs:
    """使用者電腦上的 OBS，裡面開著控制頁。收到指令就照做，再回報現在的樣子。"""
    SCENES = ['開場', '實況', '低碼率', '馬上回來', '暫離', '收播']

    def __init__(self, world, user, ws, level=5):
        self.world, self.uid, self.ws, self.level = world, user.uid, ws, level
        self.scene, self.streaming, self.dead, self.orders, self.heard, self.closed = '開場', False, False, [], [], None
        self.path, self.pulls, self.retry, self._up = f'live/{user.code}', True, 0, 0      # retry：手機回來之後，過幾秒才會再接一次
        self.program = f'prog/{user.code}'
        # 串流設定成送回中繼站的話：線路通不通、每秒送出多少、接上過幾次。線路斷了之後，那條連線過幾秒才會消失
        self.sends, self.kbps, self.rx, self.times, self.quiet = True, 4500, 0, 0, 0
        self.rtt = 60.0                           # 送回中繼站的那一段，封包來回要多久
        self.starts = True                        # 串流設定有問題的話，按了開始也不會開始，電腦上會跳出錯誤訊息
        self.busy = False                         # 忙到沒有回答控制頁
        self.end = ''                             # 為什麼沒在串流，見 obs.ENDS
        self.slow = False                         # 叫它開始，它連很久都沒有結果
        self.mine = {}                            # 在網站上自己指定的 {用途: 場景}

    def tell(self):
        return self.ws.send_json({'t': 'obs', 'level': self.level, 'scenes': self.SCENES, 'scene': self.scene, 'streaming': self.streaming, 'end': self.end})

    async def stops(self, end):
        """串流停了。end：asked＝有人在電腦上按的，broke＝OBS 自己停的。"""
        self.streaming, self.end = False, end
        await self.report()

    def use(self):
        """現在的場景，中繼站應該當作哪種用途。"""
        return next((u for u, n in self.mine.items() if n == self.scene), None) or next((u for u, n in obs.ROLES.items() if self.scene in n and u not in self.mine), '')

    async def report(self):
        n = len(self.heard)
        await self.tell()
        for _ in range(500):                      # 等後端收到。同時跑很多測試時會慢一點
            o = self.world.engine.obs.get(self.uid)
            if len(self.heard) > n and o and o.known and (o.scene, o.streaming) == (self.use(), self.streaming):
                return
            await asyncio.sleep(.01)
        raise AssertionError('後端沒有收到 OBS 的回報')

    async def answered(self):
        """等後端回一句。每次回報，後端都會回。"""
        n = len(self.heard)
        for _ in range(500):
            if len(self.heard) > n:
                return
            await asyncio.sleep(.01)
        raise AssertionError('後端沒有回')

    def pull(self, phones):
        """每秒一次。拉手機畫面的那條連線，沒接上就是空的。"""
        self._up = self._up + 1 if self.pulls and not self.dead and any(p.path == self.path for p in phones) else 0
        return [Conn('srt', f'read-{self.uid}', 'read', self.path, 'o1', False, 0, self._up * 1000)] if self._up > self.retry else []

    def push(self):
        """每秒一次。把做好的畫面送回中繼站：電腦加的時候有給地址、OBS 正在串流、那邊也收的話。"""
        to = self.setup.get('push') if self.streaming else None
        self.quiet = 0 if self.sends else self.quiet + 1
        if not to or f'path: {self.program}}}' not in self.world.config() or self.quiet > (6 if self.rx else 0):
            self.rx = 0
            return []
        if not self.rx:
            self.times += 1
            self.world.api.track.setdefault(self.program, GOOD)
        self.rx += self.kbps * 125 if self.sends else 0
        name = to.split(':')[4]
        return [Conn('srt', f'prog-{self.uid}-{self.times}', 'publish', self.program, name, False, self.rx, 0, self.rtt, (self.rx // 263200, self.rx // 263200, self.rx // 1316))]

    async def run(self):
        while True:
            m = await self.ws.receive()
            if m.type.name != 'TEXT':
                self.closed = m.data
                return
            d = m.json()
            self.heard.append(d)
            if d['t'] == 'do' and not self.dead:
                self.orders.append((d['what'], d['scene']))
                if d['what'] == 'scene':
                    self.scene = d['scene']
                else:
                    self.streaming = d['what'] == 'start' and self.starts and not self.slow
                    self.end = 'told' if d['what'] == 'stop' else 'start' if self.slow else '' if self.starts else 'broke'
                await self.tell()


class Maker:
    """scripts/cards.sh 的替身：照同一套規矩收畫素、交影片。交的是內建的離線卡，格式跟真的做出來的一樣。"""
    READY = {shape: Path(f'/cards/offline-{shape}.mp4') for shape in cards.SIZES}

    def __init__(self, world, small=lambda yuv, w, h: b'small'):
        self.dir, self.small, self.make, self.asked, self.last = world.conf.work, small, self.ready, [], b''
        os.mkfifo(self.dir / 'ask')
        self.fd = os.open(self.dir / 'ask', os.O_RDWR | os.O_NONBLOCK)
        asyncio.get_running_loop().add_reader(self.fd, self._read)
        world.addAsyncCleanup(self.stop)

    @classmethod
    def ready(cls, shape):
        return cls.READY[shape].read_bytes()

    def _read(self):
        name, size = os.read(self.fd, 200).decode().split()
        w, h = map(int, size.split('x'))
        yuv, out = self.dir / f'{name}.yuv', self.dir / f'{name}.part.mp4'
        self.last = yuv.read_bytes()
        self.asked.append((w, h))
        video = self.make(next(k for k, v in cards.SIZES.items() if v == (w, h)))
        if video is None:                         # 做不出來
            (self.dir / f'{name}.bad').touch()
        elif video:                               # 空的：一直沒有交
            (self.dir / f'{name}.jpg').write_bytes(self.small(self.last, w, h))
            out.write_bytes(video)
            out.rename(self.dir / f'{name}.mp4')
        yuv.unlink()

    async def stop(self):
        asyncio.get_running_loop().remove_reader(self.fd)
        os.close(self.fd)


class FakeTwitch:
    """Twitch 的替身：登入、換權杖、說誰追隨了。回答的樣子照它的說明文件。"""
    ID, SCOPE = 'abc123clientid', 'moderator:read:followers'

    def __init__(self, keep=1):
        self.keep = keep                          # 說好多久一定會有消息
        self.agreed, self.up, self.n, self.refresh, self.good, self.dead = None, True, 0, None, set(), set()
        self.calls, self.subs, self.sockets, self.said, self.url = [], [], [], [], ''

    def conf(self, at):
        return {'twitch_id': self.ID, 'twitch_login': f'http://{at}/oauth2', 'twitch_api': f'http://{at}/helix', 'twitch_events': f'ws://{at}/ws'}

    def app(self):
        app = web.Application()
        for path, fn in {'/oauth2/device': self.device, '/oauth2/token': self.token, '/oauth2/revoke': self.revoke, '/helix/eventsub/subscriptions': self.subscribe}.items():
            app.router.add_post(path, fn)
        app.router.add_get('/oauth2/validate', self.validate)
        app.router.add_get('/ws', self.socket)
        return app

    async def form(self, request, name):
        d = dict(await request.post())
        self.calls.append((name, d))
        if not self.up:
            raise web.HTTPServiceUnavailable
        return d if d.pop('client_id', '') == self.ID else None

    @staticmethod
    def no(message, status=400):
        return web.json_response({'status': status, 'message': message}, status=status)

    async def device(self, request):
        d = await self.form(request, 'device')
        if d is None:
            return self.no('invalid client')
        assert d == {'scopes': self.SCOPE}, d
        return web.json_response({'device_code': 'dev-secret', 'expires_in': 1800, 'interval': .02, 'user_code': 'ABCDEFGH',
                                  'verification_uri': 'https://www.twitch.tv/activate?public=true&device-code=ABCDEFGH'})

    def fresh(self):
        self.n += 1
        self.refresh = f'refresh-secret-{self.n}'
        self.good.add(f'access-secret-{self.n}')
        return web.json_response({'access_token': f'access-secret-{self.n}', 'refresh_token': self.refresh, 'expires_in': 14400, 'scope': [self.SCOPE], 'token_type': 'bearer'})

    async def token(self, request):
        d = await self.form(request, 'token')
        if d['grant_type'] == 'refresh_token':
            return self.fresh() if d['refresh_token'] == self.refresh else self.no('Invalid refresh token')       # 用過一次就作廢
        assert d['device_code'] == 'dev-secret' and d['scopes'] == self.SCOPE, d
        return self.no('authorization_pending') if self.agreed is None else self.fresh() if self.agreed else self.no('invalid device code')

    async def validate(self, request):
        access = request.headers['Authorization'].removeprefix('OAuth ')
        self.calls.append(('validate', access))
        if access not in self.good:
            return self.no('invalid access token', 401)
        return web.json_response({'client_id': self.ID, 'login': 'amy_tw', 'scopes': [self.SCOPE], 'user_id': '4242', 'expires_in': 5000})

    async def revoke(self, request):
        d = await self.form(request, 'revoke')
        self.good.discard(d['token'])
        return web.Response()

    async def subscribe(self, request):
        access = request.headers['Authorization'].removeprefix('Bearer ')
        assert request.headers['Client-Id'] == self.ID
        if access not in self.good:
            return self.no('invalid access token', 401)
        self.subs.append(await request.json())
        return web.json_response({'data': [], 'total': 1}, status=202)

    async def socket(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.sockets.append(ws)
        await self.tell(ws, 'session_welcome', session={'id': f's{len(self.sockets)}', 'status': 'connected', 'keepalive_timeout_seconds': self.keep, 'reconnect_url': None})
        async for m in ws:
            self.said.append(m.data)                  # 真的 Twitch 收到任何東西，就會把連線關掉
        return ws

    async def tell(self, ws, kind, **payload):
        await ws.send_json({'metadata': {'message_id': 'x', 'message_type': kind, 'message_timestamp': '2020-01-01T00:00:00Z'}, 'payload': payload})

    async def follow(self, ws, who, name):
        await self.tell(ws, 'notification', subscription={'type': 'channel.follow', 'version': '2', 'status': 'enabled'},
                        event={'user_id': who, 'user_login': name.lower(), 'user_name': name, 'broadcaster_user_id': '4242', 'broadcaster_user_login': 'amy_tw', 'broadcaster_user_name': 'Amy_TW',
                               'followed_at': '2020-01-01T00:00:00Z'})


async def finished(tasks):
    """等到名單上一個都不剩。不能一直 gather：剛做完、還沒移出名單的話，它馬上就回來，不會讓別人做事，會永遠轉下去（Python 3.12 起）。"""
    while tasks:
        for t in (await asyncio.wait(tasks))[0]:
            t.result()


class World(unittest.IsolatedAsyncioTestCase):
    """一整套後端，跑在暫存資料夾裡。時間由 self.clock 決定，不用真的等。"""

    async def asyncSetUp(self):
        asyncio.get_running_loop().slow_callback_duration = 2                      # GitHub 的機器有時候很慢，不要一直提醒
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for d in 'db', 'mtx', 'certs', 'backups', 'logs', 'work':
            (self.root / d).mkdir()
        self.rawkey = os.urandom(32)
        (self.root / 'dash.key').write_text(base64.b64encode(self.rawkey).decode() + '\n')
        self.conf = Conf(live_host='live.irl.test', admin_host='irl-admin.irl.test', node_host='hk1.irl.test', in_suffix='in.irl.test',
                         access_team='team', access_aud='aud-1', admin_email='owner@example.com',
                         db=self.root / 'db', mtx=self.root / 'mtx', certs=self.root / 'certs', backups=self.root / 'backups',
                         logs=self.root / 'logs', work=self.root / 'work', key=self.root / 'dash.key')
        self.clock = 1_800_000_000.0
        for m in engine, live, accounts, store, keeper, website, place, chat, mail:
            p = mock.patch.object(m, 'now', lambda: int(self.clock))
            p.start()
            self.addCleanup(p.stop)
        for m in engine, obs, weather:
            p = mock.patch.object(m, 'mono', lambda: self.clock)
            p.start()
            self.addCleanup(p.stop)
        for m, name, value in (devices, 'CHECK', .05), (devices, 'TICK', .05), (obs, 'WAIT', .5), (engine, 'PATIENCE', 1.5), (engine, 'ARRIVE', 2), (live, 'ARRIVE', 2):
            p = mock.patch.object(m, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.logged = []
        handler = logging.Handler()
        handler.emit = lambda r: self.logged.append(r.getMessage())
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)

        self.store, self.vault, self.api, self.phones, self.computers, self._came = Store(self.conf.db), Vault(self.rawkey), FakeApi(), [], [], {}
        self.applier = Applier(self.conf, self.store, self.vault, self.api)
        self.applier.GAP = self.applier.RETRY = .02
        self.accounts = Accounts(self.conf, self.store, self.vault, Passwords())
        self.accounts.throttle._clock = self.accounts.by_net._clock = self.accounts.codes._clock = lambda: self.clock
        self.engine = Engine(self.conf, self.store, self.api, self.applier)
        self.proxies, self.keys = Proxies(), []
        self.files, self.admin_files = self.pages()
        self.extras = Extras(self.conf, self.store, self.vault, self.accounts, self.engine)
        self.addAsyncCleanup(self.extras.close)
        self.site = Site(self.conf, self.store, self.vault, self.accounts, self.engine, self.extras, self.proxies, self.files)

        async def jwks():
            return {'keys': self.keys}
        self.access = Access(self.conf, jwks)
        self.port = await self._listen(self.site.app())
        self.admin_port = await self._listen(self.admin_app())
        self.ctl_port = await self._listen(self.admin_app(trusted=True))
        self.http = ClientSession(cookie_jar=DummyCookieJar())
        self.addAsyncCleanup(self.http.close)
        self.task = asyncio.ensure_future(self.applier.run())

    async def asyncTearDown(self):
        self.task.cancel()
        self.store.close()

    def pages(self):
        """使用者的網站和管理頁的檔案。這裡只有空白的頁面，瀏覽器測試（tests/web/serve.py）才換成真的。"""
        (self.root / 'web').mkdir()
        for name in {n for n in PAGES.values() if n.endswith('.html')}:
            (self.root / 'web' / name).write_text('<!doctype html>')
        blank = Files(PAGES, self.root / 'web')
        return blank, blank

    def admin_app(self, trusted=False):
        return Admin(self.conf, self.store, self.accounts, self.engine, self.extras, self.admin_files, self.access, trusted=trusted).app()

    async def _listen(self, app):
        r = runner(app, .1)
        await r.setup()
        self.addAsyncCleanup(r.cleanup)
        await web.TCPSite(r, '127.0.0.1', 0).start()
        return r.addresses[0][1]

    async def mailing(self):
        """可以寄信了：都寄到替身，放在 self.post.letters。"""
        self.post = PostOffice('live@irl.test', MAIL_TOKEN)
        (self.root / 'mail.key').write_text(f'{MAIL_TOKEN}\n')
        for k, v in {'mail_host': 'localhost', 'mail_port': await self.post.start(), 'mail_from': self.post.user, 'mail_reply': 'support@irl.test', 'mail_key': self.root / 'mail.key'}.items():
            object.__setattr__(self.conf, k, v)
        self.addAsyncCleanup(self.post.stop)
        p = mock.patch.object(mail, 'tls', lambda: certificate()[1])
        p.start()
        self.addCleanup(p.stop)

    async def delivered(self):
        """等背景寄的信都寄完。"""
        await finished(self.accounts.mail._going)

    # ── 常用的動作 ──

    async def admin(self, path, **data):
        """站長在管理頁做的事。"""
        return await Browser(self, port=self.ctl_port).post(f'/api/{path}', **data)

    async def user(self, name='amy', key=KEY, tried=True):
        status, r = await self.admin('invite', nick=name)
        self.assertEqual(status, 200, r)
        f = User(self)
        f.uid = r['who']
        self.assertEqual((await f.post('/api/accept', code=r['link'].split('#')[1], login=name, password=PASSWORD, agree=True))[0], 200)
        await f.me()
        f.code = self.store.core.val('SELECT code FROM channels WHERE user_id=?', f.uid)
        if key:
            self.assertEqual((await f.post('/api/me/target', key=key))[0], 200)
        status, d = await f.post('/api/me/device', label='手機')
        self.assertEqual(status, 200, d)
        f.device, f.setup = d['name'], d
        f.secret = d['srt']['streamid'].split(':')[-1]
        if tried:
            self.engine.set(f.uid, tried=1)
        return f

    async def door(self, path, code, origin='https://live.irl.test'):
        """用一把碼打開控制頁或浮層的 WebSocket。"""
        ws = await self.http.ws_connect(f'http://127.0.0.1:{self.port}{path}', headers={'Host': 'live.irl.test', 'Origin': origin})
        self.addAsyncCleanup(ws.close)
        await ws.send_json({'code': code})
        return ws

    async def computer(self, f, level=5, setup=None, via=False, **k):
        """使用者在電腦的 OBS 匯入場景檔，控制頁連上來了。via：電腦打不開 Twitch，OBS 把畫面送回中繼站。k：連上來的時候，OBS 是什麼樣子。"""
        if setup is None:
            status, setup = await f.post('/api/me/obs', label='電腦', via=via)
            self.assertEqual(status, 200, setup)
        ws = await self.door('/ws/agent', setup['agent'].split('#')[1])
        self.assertEqual((await ws.receive_json(timeout=5))['t'], 'hello')
        o = FakeObs(self, f, ws, level)
        o.setup = setup
        for name, value in k.items():
            setattr(o, name, value)
        task = asyncio.ensure_future(o.run())
        self.addCleanup(task.cancel)
        await o.report()
        self.computers.append(o)
        return o

    async def seconds(self, n):
        """過 n 秒。每一秒都做一次取樣、看格式、自動判斷，並等背景的工作做完。"""
        for _ in range(n):
            self.clock += 1
            for p in self.phones:
                p.second()
            for o in self.computers:              # 控制頁每 5 秒會報一次平安
                if o.busy:
                    await o.ws.send_json({'t': 'busy'})
                    await o.answered()
                elif not o.dead:
                    self.engine.obs[o.uid].seen = self.clock
            self.api.list = [p.conn() for p in self.phones] + [c for o in self.computers for c in o.pull(self.phones) + o.push()]
            self.api.list += self.writers()
            await self.engine.sample()
            await self.engine.look()
            self.engine.act()
            await finished(self.engine._tasks)
            if int(self.clock) % 5 == 0:
                self.engine.chart()

    def writers(self):
        """norm.sh 的替身：設定檔說輪到誰，而且那邊的畫面來了 2 秒以上，它就在寫 out。"""
        came, out = {}, []
        for c in self.api.list:
            if c.state == 'publish':
                came[c.path] = self._came.get(c.path, 0) + 1
        self._came = came
        for path, n in came.items():
            kind, _, code = path.partition('/')
            name = f"{'b' if kind == 'prog' else 'w'}-{code}"
            if n > 2 and f'# on {name}\n' in self.config():
                out.append(Conn('srt', f'out-{name}', 'publish', f'out/{code}', name, True, 0, 0))
        return out

    async def until(self, ready):
        """等背景的工作做完，最多 5 秒。"""
        for _ in range(250):
            if ready():
                return
            await asyncio.sleep(.02)
        self.fail('等不到')

    def channel(self, f):
        return self.engine.channel(f.uid)

    def config(self):
        return (self.conf.mtx / 'mediamtx.yml').read_text()

    def path_config(self, name):
        """設定檔裡某一條路徑的內容。"""
        out, on = [], False
        for line in self.config().splitlines():
            if line.startswith('  ') and not line.startswith('   '):
                on = line == f'  {name}:'
            elif on:
                out.append(line)
        return '\n'.join(out)


__all__ = ['MAIL_TOKEN', 'FakeApi', 'FakeObs', 'FakeTwitch', 'Maker', 'Phone', 'Browser', 'User', 'World', 'PASSWORD', 'KEY', 'GOOD', 'Conn', 'mtx', 'mtx_hash', 'unittest', 'mock']

"""使用者的網站：註冊、登入、直播、設定。

- 自己註冊的人（guest）只能看看：能用的每一項都要另外寫明，沒寫的就是不能用。見 me()。
- 網址裡沒有編號。使用者用的 API 全部是 /api/me/…，是誰由登入狀態決定，沒有東西可以改。
- 寫入動作要三樣都對：登入狀態、來源（Origin）完全相同、CSRF 權杖。
- 回應只有明確列出的欄位。
"""
import asyncio
import base64
import gzip
import hashlib
import hmac
import ipaddress
import json
import logging
import mimetypes
import re
import socket
import struct
from contextlib import suppress
from urllib.parse import quote

from aiohttp import WSMsgType, web

from . import features
from .accounts import FRESH, SESSION
from .cards import BYTES, SIZES, unpack
from .chat import NAME
from .devices import clock
from .errors import Refused
from .live import tried
from .loop import where
from .mail import address
from .mtx import NotApplied
from .obs import ROLES
from .oops import KEY as OOPS
from .oops import SITE, Oops
from .store import now
from .timeline import timeline
from .turnstile import CLOUDFLARE, Turnstile

log = logging.getLogger('web')
COOKIE = '__Host-sid'
TWITCH_KEY = re.compile(r'live_[A-Za-z0-9_]{10,100}')
PAGES = {'/': 'index.html', '/join': 'index.html', '/forgot': 'index.html', '/i': 'index.html', '/r': 'index.html', '/m': 'index.html', '/o': 'o.html', '/agent': 'agent.html', '/clock': 'clock.html',
         '/sw.js': 'sw.js',                                        # 要放在最上層，才管得到 /o 和 /agent
         '/share.png': 'share.png'}                                # 貼網址時的預覽圖。聊天軟體會記住網址，所以更新之後也不能變
MOST = {'publish': 5, 'read': 3, 'agent': 3, 'overlay': 6, 'loc': 5}       # 一個人每種碼最多幾把
TILE = re.compile(r'[a-z0-9-]{1,40}\.pmtiles')                 # 地圖資料的檔名，有放才有地圖
PIECE = re.compile(r'bytes=(\d{1,12})-(\d{1,12})')               # 一小段，頭尾都要寫
CITIES = [[k, tw, cn] for k, (tw, cn, *_) in features.CITIES.items()]
OBS_CSS = " 'sha256-Yd1GhiWi47kUsi/SDfKQTY7E39TboDOQOjTJBsT0GQg='"     # OBS 會在瀏覽器來源裡塞這段預設的 CSS，只放行這一段


class Proxies:
    """只相信 tunnel 和 caddy 這兩個容器說的「真正的 IP」。"""

    def __init__(self):
        self.tunnel, self.caddy = set(), set()

    async def run(self):
        while True:
            for name in ('tunnel', 'caddy'):
                try:
                    found = await asyncio.get_running_loop().getaddrinfo(name, None, family=socket.AF_INET)
                    setattr(self, name, {a[4][0] for a in found})
                except OSError:
                    setattr(self, name, set())
            await asyncio.sleep(60)

    def net(self, request):
        """稽核紀錄用：國家和前三段。完整的 IP 不存。"""
        ip, country = request.remote or '', ''
        if ip in self.tunnel:
            country = request.headers.get('CF-IPCountry', '')[:2]
            ip = request.headers.get('CF-Connecting-IP', '')
        elif ip in self.caddy:
            ip = request.headers.get('X-Forwarded-For', '').split(',')[-1].strip()
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return country
        return f"{country} {ipaddress.ip_network(f'{a}/{24 if a.version == 4 else 48}', strict=False)}".strip()


def security_headers(connect, worker=False, styles='', human=False):
    csp = (f"default-src 'none'; script-src 'self'{f' {CLOUDFLARE}; frame-src {CLOUDFLARE}' if human else ''}; style-src 'self'{styles}; "
           f"img-src 'self' data: blob:; connect-src 'self' {connect}; " + ("worker-src 'self'; " if worker else '')
           + "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
    return {
        'Content-Security-Policy': csp, 'Strict-Transport-Security': 'max-age=31536000', 'Referrer-Policy': 'no-referrer',
        'X-Content-Type-Options': 'nosniff', 'Cross-Origin-Opener-Policy': 'same-origin',
        'Permissions-Policy': 'camera=(), microphone=(), geolocation=()'}


class Files:
    """網頁檔案。啟動時全部讀進記憶體，只給得出清單上有的檔案。

    程式和樣式的網址裡有這一版的記號：/s/<記號>/app.js。內容一變，整組網址就跟著換，瀏覽器不會把新舊檔案混在一起用。
    只說 no-cache 不夠：Cloudflare 會改成「4 小時內不用再問」，見 docs/decisions.md。
    """

    # 更新之前就打開的頁面，會要已經換掉的程式。給它這一段，讓它自己重新載入。每個網址只試一次
    GONE = b"if (!sessionStorage.getItem(import.meta.url)) { sessionStorage.setItem(import.meta.url, 1); location.reload(); }\n"

    # 只有寫程式的人才需要的註解不送出去，網站小了一成半。JS 只拿掉整行都是註解的。換行都留著，出錯時的行號才對得起來
    NOTES = {'.js': re.compile(rb'^[ \t]*(?://[^\n]*|/\*\*(?:(?!\*/).)*\*/[ \t]*)$', re.M | re.S), '.css': re.compile(rb'/\*(?:(?!\*/).)*\*/', re.S)}

    def __init__(self, pages, *roots, host=''):
        found = {(name := f.relative_to(root).as_posix()): self._bare(name, f.read_bytes()) for root in roots for f in root.rglob('*') if f.is_file()}
        every = hashlib.sha256()
        for name in sorted(found):
            every.update(name.encode() + b'\0' + hashlib.sha256(found[name]).digest())
        self.build = every.hexdigest()[:12]
        base = f'/s/{self.build}/'
        self._by_path = {base + name: self._entry(name, data, 'public, max-age=31536000, immutable') for name, data in found.items()}
        for path, name in pages.items():
            if name in found:
                text = not name.endswith('.png')
                self._by_path[path] = self._entry(name, found[name].replace(b'"/s/', f'"{base}'.encode()).replace(b'//live.example.com/', f'//{host}/'.encode()) if text else found[name], 'no-cache')

    def text(self, name):
        """某一個檔案的內容，沒有就是空的。"""
        return self._by_path.get(f'/s/{self.build}/{name}', (b'',))[0].decode()

    @classmethod
    def _bare(cls, name, data):
        """map/ 是別人寫的，裡面的授權聲明要留著。"""
        notes = None if name.startswith('map/') else cls.NOTES.get('.' + name.rpartition('.')[2])
        return notes.sub(lambda m: b'\n' * m[0].count(b'\n'), data) if notes else data

    @staticmethod
    def _entry(name, data, keep):
        kind, small = mimetypes.guess_type(name)[0] or 'application/octet-stream', gzip.compress(data, 9, mtime=0)
        if kind.startswith('text/') or kind == 'application/javascript':
            kind += '; charset=utf-8'
        # no-transform：Cloudflare 不要改內容，也不要重新壓縮。它還是可能把 ETag 改成 W/ 開頭的
        return data, small if len(small) < len(data) else None, {
            'Content-Type': kind, 'ETag': '"' + hashlib.sha256(data).hexdigest()[:20] + '"', 'Cache-Control': f'{keep}, no-transform', 'Vary': 'Accept-Encoding'}

    async def serve(self, request):
        entry = self._by_path.get(request.path)
        if not entry:
            if request.path.startswith('/s/') and request.path.endswith('.js'):
                return web.Response(body=self.GONE, content_type='application/javascript', charset='utf-8', headers={'Cache-Control': 'no-store'})
            raise web.HTTPNotFound
        data, small, headers = entry
        if request.headers.get('If-None-Match', '').removeprefix('W/') == headers['ETag']:
            return web.Response(status=304, headers={k: v for k, v in headers.items() if k != 'Content-Type'})
        if small and 'gzip' in request.headers.get('Accept-Encoding', ''):
            return web.Response(body=small, headers={**headers, 'Content-Encoding': 'gzip'})
        return web.Response(body=data, headers=headers)


def answer(data, status=200, **headers):
    return web.json_response(data, status=status, headers={'Cache-Control': 'no-store', **headers},
                             dumps=lambda x: json.dumps(x, ensure_ascii=False, separators=(',', ':')))


def reply(out):
    """每個動作的回答。沒有要說的，就說做好了。"""
    return out if isinstance(out, web.Response) else answer(out or {'ok': True})


@web.middleware
async def errors(request, handler):
    """程式來問的，錯誤只回代號；人打開的，回看得懂的頁面（oops.py）。細節只寫程式的位置，不寫內容，因為內容可能有秘密。"""
    more = {}
    try:
        return await handler(request)
    except Refused as e:
        code, status, more = e.code, e.status, e.extra
    except NotApplied:
        code, status = 'notlive', 503
    except web.HTTPException as e:
        code, status = 'http', e.status
    except Exception as e:
        log.error('%s %s：%s', request.method, request.path, where(e))
        code, status = 'server', 500
    # 瀏覽器打開一頁時，一定會說要 text/html；網頁裡的程式、手機的 App 來問的時候不會
    if 'text/html' in request.headers.get('Accept', '') or code == 'http' and not request.path.startswith('/api/'):
        return request.app[OOPS].page(request, status)
    return answer({'error': code, **more}, status)


def runner(app, wait=2):
    """網址和標頭放寬到 32 KB，比 Cloudflare 讓人送的還長。aiohttp 讀不下的時候，會自己回一段英文，換不掉。"""
    return web.AppRunner(app, access_log=None, shutdown_timeout=wait, max_line_size=32 << 10, max_field_size=32 << 10)


async def pixels(request):
    """一張畫好的圖片：原始的畫素，或用 gzip 壓過的。"""
    data = bytearray()
    async for part in request.content.iter_chunked(1 << 16):
        data += part
        if len(data) > BYTES + 4096:
            raise Refused('picture', 413)
    data = unpack(bytes(data))
    if data is None:
        raise Refused('picture')
    return data


async def body(request):
    if request.content_type != 'application/json':
        raise Refused('json', 415)
    try:
        data = await request.json()
    except ValueError:
        raise Refused('json') from None
    if not isinstance(data, dict):
        raise Refused('json')
    return data


class Site:
    """使用者的網站。"""

    def __init__(self, conf, store, vault, accounts, engine, extras, proxies, files):
        self.conf, self.store, self.core, self.vault = conf, store, store.core, vault
        self.accounts, self.engine, self.extras, self.proxies, self.files = accounts, engine, extras, proxies, files
        self.turnstile, self.mail, self.codes = Turnstile(conf), accounts.mail, accounts.codes
        self._drawing = set()                    # 正在換「馬上回來」圖片的人
        self.origins = conf.origins()
        self.hosts = {o.removeprefix('https://') for o in self.origins}
        sockets = ' '.join(sorted(o.replace('https://', 'wss://') for o in self.origins))
        self.headers, self.overlay_headers = security_headers(sockets, human=bool(conf.turnstile)), security_headers(sockets, worker=True, styles=OBS_CSS)

    def app(self):
        app = web.Application(middlewares=[errors, self.gate], client_max_size=64 * 1024)
        app[OOPS] = Oops(self.files, SITE)
        app.on_response_prepare.append(self._add_headers)
        r = app.router
        r.add_get('/healthz', self.healthz)
        r.add_get('/api/now', self.what_time)
        r.add_get('/ws', self.socket)
        for path, fn in {
            '/api/login': self.login, '/api/join/code': self.join_code, '/api/join': self.join, '/api/forgot/code': self.forgot_code, '/api/forgot': self.forgot,
            '/api/phone': self.phone, '/api/link': self.link, '/api/accept': self.accept, '/api/reset': self.reset,
        }.items():
            r.add_post(path, self.open(fn))
        r.add_get('/api/me', self.me(self.profile, 'phone', guest=self.visitor))
        r.add_get('/api/me/state', self.me(self.everything, 'phone'))
        r.add_get('/api/me/keys', self.me(self.keys))
        r.add_get('/api/me/scenes', self.me(self.scenes))
        r.add_get('/api/me/features', self.me(self.features, guest=self.samples))
        r.add_get('/api/me/card', self.me(self.card))
        r.add_post('/api/me/card', self.me(self.new_card, read=None))
        self.extras.devices.add_to(r, self._same_origin, self.files.build)
        r.add_get('/tiles/', self.maps)
        r.add_get('/tiles/{name}', self.tiles)
        for path, fn, scope, fresh in (
            ('logout', self.logout, 'phone', False), ('again', self.again, 'full', False), ('password', self.password, 'full', True),
            ('email/code', self.email_code, 'full', True), ('email', self.email, 'full', True),
        ):
            r.add_post(f'/api/me/{path}', self.me(fn, scope, fresh, guest=fn))
        r.add_post('/api/me/ask', self.me(None, guest=self.ask))
        r.add_post('/api/me/leave', self.me(None, fresh=True, guest=self.leave))
        for path, fn, scope, fresh in (
            ('live', self.live, 'phone', False), ('settings', self.settings, 'full', False), ('scenes', self.scenes, 'full', False),
            ('target', self.target, 'full', True),
            ('device', self.device, 'full', True), ('revoke', self.revoke, 'full', False), ('obs', self.obs, 'full', True),
            ('feature', self.feature, 'full', False), ('alert', self.alert, 'full', False), ('follow', self.follow, 'full', False), ('overlay', self.overlay, 'full', True), ('loc', self.loc, 'full', True),
            ('share', self.share, 'full', False), ('home', self.home, 'full', False),
        ):
            r.add_post(f'/api/me/{path}', self.me(fn, scope, fresh))
        r.add_get('/{path:.*}', self.files.serve)
        return app

    async def _add_headers(self, request, response):
        for k, v in (self.overlay_headers if request.path in ('/o', '/agent', '/clock') else self.headers).items():
            response.headers.setdefault(k, v)
        response.headers.pop('Server', None)

    # ── 進門的檢查 ──

    @web.middleware
    async def gate(self, request, handler):
        if request.host not in self.hosts and request.path != '/healthz':
            raise Refused('host', 421)
        return await handler(request)

    def _same_origin(self, request):
        """同一個網域下還有家裡的服務，SameSite 擋不住它們，所以來源要完全相同才放行。"""
        if request.headers.get('Origin') not in self.origins:
            raise Refused('origin', 403)

    def open(self, fn):
        """還沒登入也能用的：登入、註冊、忘記密碼、接受邀請、手機登入碼。"""
        async def handler(request):
            self._same_origin(request)
            return reply(await fn(request, await body(request)))
        return handler

    def _session(self, request):
        s = self.accounts.session(request.cookies.get(COOKIE))
        if not s:
            raise Refused('login', 401, **self._door())
        return s

    def _joinable(self):
        """有沒有開放註冊。Cloudflare 的驗證和寄信，少了一樣都不行。"""
        return self.store.get('join') == '1' and bool(self.turnstile.asks()) and self.mail.ready

    def _contact(self):
        """怎麼聯絡站長：管理頁寫的，沒寫就是問題回報的信箱。"""
        return self.store.get('contact') or self.conf.mail_reply

    def _door(self):
        """登入頁要知道的：要不要放 Cloudflare 的驗證、能不能自己註冊、能不能用 Email 重設密碼、怎麼聯絡站長。"""
        return {**self.turnstile.asks(), **{k: v for k, v in {'open': self._joinable(), 'mail': self.mail.ready, 'contact': self._contact()}.items() if v}}

    def me(self, fn, scope='full', fresh=False, read=body, guest=None):
        """要登入才能用的。scope='phone'：手機登入碼進來的也可以；fresh：15 分鐘內輸入過密碼才可以。

        guest：還不能直播的人來的時候做什麼，沒寫就是不能用。fn 是 None：只有他們會用到。
        """
        async def handler(request):
            s = self._session(request)
            looking = s['state'] == 'guest'
            run = guest if looking else fn
            if not run:
                raise Refused('guest' if looking else 'member', 403)
            data = None
            if request.method != 'GET':
                self._same_origin(request)
                if not hmac.compare_digest(request.headers.get('X-CSRF', '').encode(), s['csrf'].encode()):
                    raise Refused('csrf', 403)
                if looking:
                    self.accounts.pace(s['uid'])
                data = await read(request) if read else None
            if scope == 'full' and s['scope'] != 'full':
                raise Refused('scope', 403)
            if fresh and now() - s['auth_at'] > FRESH:
                raise Refused('again', 403)
            return reply(await run(request, s, data))
        return handler

    def _enter(self, request, uid, scope='full', device='', action='login'):
        r = answer({'ok': True})
        r.set_cookie(COOKIE, self.accounts.open_session(uid, scope, device), max_age=SESSION, path='/', secure=True, httponly=True, samesite='Lax')
        self.store.audit(f'u{uid}', action, net=self.proxies.net(request))
        return r

    # ── 還沒登入 ──

    async def healthz(self, request):
        """MediaMTX 有回應才回 200。內容是 failover.py 會看的格式。"""
        with suppress(Exception):
            if await self.engine.api.alive():
                return answer({'name': 'irl'})
        return answer({}, 503)

    async def what_time(self, request):
        """給測延遲的時鐘對時。"""
        return answer({'now': clock()})

    async def login(self, request, d):
        before, device, login = self.accounts.session(request.cookies.get(COOKIE)), '', str(d.get('login', ''))
        # 手機登入碼進來的，要看設定時補輸入密碼：已經知道是本人的手機，不用再驗證。App 裡的瀏覽器也不一定過得了
        known = before and self.core.val('SELECT 1 FROM users WHERE id=? AND login=?', before['uid'], login)
        human = known or await self.turnstile.check(d.get('human'), 'login')
        uid = await self.accounts.login(login, d.get('password', ''), self.proxies.net(request))
        if before:
            self.accounts.close_session(before['hash'])
            # 還是記得是哪支手機，作廢那支手機時才會一起登出
            device = before['device'] if before['uid'] == uid else ''
        return self._enter(request, uid, 'full', device, 'login' if human else 'login-unchecked')

    @staticmethod
    def _lang(d):
        return 'cn' if d.get('lang') == 'cn' else 'tw'

    def _have(self, who):
        """這個 Email 已經有帳號時，信裡要寫的。"""
        return {'what': 'off' if who['state'] == 'disabled' else 'have', 'login': who['login'], 'link': f'https://{self.conf.live_host}/forgot'}

    async def join_code(self, request, d):
        """自己註冊，第一步：寄驗證碼。Email 是不是已經有帳號，只有收到信的人知道，網頁上的回答都一樣。

        Cloudflare 的權杖只能用一次，所以這裡就知道不行的，先看完再去問。
        """
        if not self._joinable():
            raise Refused('closed', 403)
        to, net = address(d.get('email', '')), self.proxies.net(request)
        self.codes.allow('join', to, net)
        await self.turnstile.must(d.get('human'))
        code, who = self.codes.new('join', to, net), self.accounts.by_email(to)
        await self.mail.send(to, self._lang(d), **(self._have(who) if who else {'what': 'join', 'code': code}))

    async def join(self, request, d):
        """第二步：驗證碼對了，才建立帳號。帳號有沒有人用，也是到這裡才會說。"""
        if not self._joinable():
            raise Refused('closed', 403)
        to = address(d.get('email', ''))
        self.codes.check('join', to, d.get('code', ''))
        uid = await self.accounts.join(str(d.get('login', '')), str(d.get('password', '')), to)
        self.codes.done('join', to)
        return self._enter(request, uid, action='join')

    async def forgot_code(self, request, d):
        """忘記密碼，第一步：寄驗證碼。沒有這個帳號也不說，所以不等信寄出去就回答。"""
        if not self.mail.ready:
            raise Refused('mail', 503)
        to, net = address(d.get('email', '')), self.proxies.net(request)
        self.codes.allow('forgot', to, net)
        await self.turnstile.check(d.get('human'), 'forgot')
        code, who = self.codes.new('forgot', to, net), self.accounts.by_email(to)
        if who:
            self.mail.soon(to, self._lang(d), **(self._have(who) if who['state'] == 'disabled' else {'what': 'forgot', 'code': code, 'login': who['login']}))

    async def forgot(self, request, d):
        """第二步：驗證碼對了，換成新的密碼，順便登入。"""
        to = address(d.get('email', ''))
        self.codes.check('forgot', to, d.get('code', ''))
        uid = await self.accounts.forgot(to, d.get('password', ''))
        self.codes.done('forgot', to)
        self.engine.close(uid)
        return self._enter(request, uid, action='forgot')

    async def phone(self, request, d):
        uid, device = self.accounts.phone_login(d.get('code', ''))
        return self._enter(request, uid, 'phone', device, 'login-phone')

    async def link(self, request, d):
        """打開邀請或重設的連結時，先看還能不能用。"""
        kind = d.get('kind')
        if kind not in ('invite', 'reset'):
            raise Refused('link', 410)
        row = self.accounts.look(kind, d.get('code', ''))
        return answer({'nick': row['nick'], 'region': row['region'], 'login': row['login'] if kind == 'reset' else None})

    async def accept(self, request, d):
        if d.get('agree') is not True:            # 要勾「我知道」才能設密碼
            raise Refused('agree')
        uid = await self.accounts.accept(d.get('code', ''), d.get('login', ''), d.get('password', ''))
        china = self.core.val('SELECT region FROM users WHERE id=?', uid) == 'cn'
        self._save_settings(uid, {'lang': self._lang(d), 'china': china})
        self.engine.applier.poke()                # 開好的頻道放進設定檔
        return self._enter(request, uid)

    async def reset(self, request, d):
        uid = await self.accounts.reset(d.get('code', ''), d.get('password', ''))
        self.engine.close(uid)
        return self._enter(request, uid)

    # ── 只註冊、還不能直播的 ──

    async def visitor(self, request, s, d):
        uid = s['uid']
        u, a = self.core.one('SELECT nick,login,email FROM users WHERE id=?', uid), self.core.one('SELECT at,twitch,about,contact,answer,reason FROM asks WHERE user_id=?', uid)
        return {'guest': True, 'nick': u['nick'], 'login': u['login'], 'email': u['email'], 'mail': self.mail.ready, 'scope': s['scope'], 'csrf': s['csrf'], 'fresh': now() - s['auth_at'] <= FRESH,
                'ask': dict(a) if a else None, 'full': self.accounts.full(), 'contact': self._contact(), 'follow': bool(self.conf.twitch_id), 'build': self.files.build}

    async def samples(self, request, s, d):
        """功能頁用的：每一項都是預設值。怎麼改都只在對方的瀏覽器裡，不會存下來。"""
        return {'features': features.load(None), 'items': [], 'cities': CITIES, 'follow': {'state': 'off', 'login': None} if self.conf.twitch_id else None,
                'loc': {'linked': False, 'share': True, 'secs': None, 'china': False, 'home': False}}

    async def ask(self, request, s, d):
        """申請直播。"""
        if d.get('agree') is not True:
            raise Refused('agree')
        self.accounts.ask(s['uid'], *(d.get(k, '') for k in ('twitch', 'about', 'contact')), self._lang(d))
        self.store.audit(f"u{s['uid']}", 'ask', net=self.proxies.net(request))
        return await self.visitor(request, s, d)

    async def leave(self, request, s, d):
        """自己刪除帳號。"""
        self.store.forget(s['uid'])
        self.store.audit(f"u{s['uid']}", 'leave')

    # ── 登入以後 ──

    async def profile(self, request, s, d):
        uid = s['uid']
        ch = self.engine.channel(uid)
        u = self.core.one('SELECT nick,login,email,region FROM users WHERE id=?', uid)
        return {
            'nick': u['nick'], 'login': u['login'], 'region': u['region'], 'scope': s['scope'], 'csrf': s['csrf'],
            'fresh': now() - s['auth_at'] <= FRESH, 'contact': self._contact(),
            **({'email': u['email'], 'mail': self.mail.ready} if s['scope'] == 'full' else {}),      # 用手機登入碼進來的看不到
            'mode': ch['mode'], 'auto': bool(ch['auto']), 'tried': tried(ch), 'offair': ch['offair_min'], 'card': ch['card'], 'own': self.store.setting(uid, 'card'),
            'target': self.core.val('SELECT last4 FROM targets WHERE user_id=?', uid), 'settings': self._settings(uid), 'follow': bool(self.conf.twitch_id)}

    async def everything(self, request, s, d):
        return self._hello(s['uid'])

    def _hello(self, uid):
        events = self.store.user(uid).all('SELECT at,kind,info FROM events WHERE at>? ORDER BY id DESC LIMIT 200', now() - 86400)
        return {**self.engine.view(uid), 't': 'hello', 'build': self.files.build, 'points': list(self.engine.live(self.engine.channel(uid)).points),
                'events': timeline([(e['at'], e['kind'], json.loads(e['info'])) for e in reversed(events)])[:30],
                'chat': self.extras.chat.lines(uid), 'room': bool(self.store.setting(uid, 'twitch'))}

    async def logout(self, request, s, d):
        self.accounts.close_session(s['hash'])
        self.engine.close(s['uid'])

    async def again(self, request, s, d):
        await self.accounts.again(s['uid'], s['hash'], d.get('password', ''))

    async def live(self, request, s, d):
        await self.engine.do(s['uid'], str(d.get('do', '')))
        return self.engine.view(s['uid'])

    async def password(self, request, s, d):
        await self.accounts.change_password(s['uid'], d.get('password', ''), s['hash'])
        self.engine.close(s['uid'])

    async def email_code(self, request, s, d):
        """設定或更改 Email，第一步：寄驗證碼到新的地址，才知道是本人的、沒有打錯。"""
        to, net = address(d.get('email', '')), self.proxies.net(request)
        if to == self.accounts.email(s['uid']):
            raise Refused('sameemail')
        code, who = self.codes.new('email', to, net), self.accounts.by_email(to)
        await self.mail.send(to, self._lang(d), **(self._have(who) if who else {'what': 'email', 'code': code}))

    async def email(self, request, s, d):
        """第二步：驗證碼對了才換。原本的地址也會收到通知。"""
        uid, to = s['uid'], address(d.get('email', ''))
        self.codes.check('email', to, d.get('code', ''))
        old = self.accounts.set_email(uid, to)
        self.codes.done('email', to)
        self.store.audit(f'u{uid}', 'email', net=self.proxies.net(request))
        self.mail.soon(old, self._lang(d), 'moved', login=self.core.val('SELECT login FROM users WHERE id=?', uid))
        return {'email': to}

    async def target(self, request, s, d):
        """Twitch 的串流金鑰。只能寫，不能讀回來；之後只顯示末 4 碼。"""
        uid, key = s['uid'], d.get('key')
        self._not_live(uid)
        if key is None:
            self.core.run('DELETE FROM targets WHERE user_id=?', uid)
            return None
        key = str(key).strip()
        if not TWITCH_KEY.fullmatch(key):
            raise Refused('twitchkey')
        self.core.run("INSERT INTO targets VALUES(?,'twitch',?,?,?) ON CONFLICT DO UPDATE SET secret=excluded.secret, last4=excluded.last4, updated_at=excluded.updated_at",
                      uid, self.vault.seal(key, f'{uid}:twitch'), key[-4:], now())
        self.engine.set(uid, tried=0)             # 換了金鑰要重新試播，不然貼錯也會自動開播
        self.engine.note(uid, 'target')
        return {'target': key[-4:]}

    async def scenes(self, request, s, d):
        """OBS 的哪個場景做什麼用。沒有選過的照名稱找；空的是不要切過去。"""
        uid, mine = s['uid'], self.store.setting(s['uid'], 'scenes', {})
        obs = self.engine.obs.get(uid)
        if d:
            if not all(role in ROLES and isinstance(name, str) and len(name) <= 200 for role, name in d.items()):
                raise Refused('value')
            # 一個場景只能有一種用途：選給別的用途，原本的就不算了
            mine = {role: name for role, name in {**mine, **d}.items() if role in d or not name or name not in d.values()}
            self.store.keep(uid, 'scenes', mine)
            if obs:
                obs.choose(mine)
        seen = obs and obs.alive and obs.known
        return {'all': obs.all if seen else None, 'now': obs.names if seen else {}, 'mine': mine}

    def _settings(self, uid):
        """只有這四項給前端。隱私區的圓心也存在同一張表，不能整張回傳。"""
        return {k: self.store.setting(uid, k, d) for k, d in (('lang', None), ('china', False), ('twitch', ''), ('orders', False))}

    def _save_settings(self, uid, d):
        good = {'lang': lambda v: v in ('tw', 'cn'), 'china': lambda v: isinstance(v, bool), 'orders': lambda v: isinstance(v, bool), 'twitch': lambda v: isinstance(v, str) and (not v or NAME.fullmatch(v))}
        if not all(good[k](v) for k, v in d.items()):
            raise Refused('value')
        for k, v in d.items():
            self.store.keep(uid, k, v)
        if d.get('china'):                        # 人在中國大陸：手邊的位置馬上丟掉
            self.extras.places.of(uid).clear()

    async def settings(self, request, s, d):
        uid, channel, mine, mode = s['uid'], {}, {}, None
        for k, v in d.items():
            if k in ('lang', 'china', 'twitch', 'orders'):
                mine[k] = v
            elif k == 'auto' and isinstance(v, bool):
                channel['auto'] = int(v)
            elif k == 'offair' and v in (5, 10, 30) and not isinstance(v, bool):
                channel['offair_min'] = v
            elif k == 'card' and v in ('landscape', 'portrait'):
                channel['card'] = v
            elif k == 'mode' and v in ('relay', 'obs', 'via'):
                mode = v
            else:
                raise Refused('value')
        # 直播中換播出方式要用「改成只用手機播」；換離線卡會讓送到 Twitch 的連線重來
        if mode or 'card' in channel:
            self._not_live(uid)
        self._save_settings(uid, mine)
        if channel:
            self.engine.set(uid, **channel)
            if 'card' in channel:
                self.engine.applier.cards.drop(uid)      # 選了內建的畫面，自己的那一張就不留
                self.engine.applier.poke()
        if mode:
            await self.engine.choose(uid, mode)

    async def card(self, request, s, d):
        """自己的「馬上回來」圖片，縮小的。"""
        small = self.engine.applier.cards.small(s['uid'])
        if not small:
            raise web.HTTPNotFound
        return web.Response(body=small, content_type='image/jpeg', headers={'Cache-Control': 'no-store'})

    async def new_card(self, request, s, d):
        """換上自己的圖片。要做幾秒，做好時如果已經在播，就不換：換了會讓送到 Twitch 的連線重來。"""
        uid, shape, cards = s['uid'], request.query.get('shape'), self.engine.applier.cards
        if uid in self._drawing:                 # 一張就要好幾 MB 的記憶體，所以一個人一次只收一張
            raise Refused('nocard', 503)
        self._drawing.add(uid)
        try:
            data = await pixels(request)
            if shape not in SIZES:
                raise Refused('value')
            self._not_live(uid)
            made = await cards.make(shape, data)
            self._not_live(uid)
            cards.keep(uid, shape, *made)
        finally:
            self._drawing.discard(uid)
        self.engine.applier.poke()

    def _not_live(self, uid):
        if self.engine.channel(uid)['air'] != 'off':
            raise Refused('onair', 409)

    async def keys(self, request, s, d):
        return {'keys': self.accounts.keys(s['uid'])}

    async def device(self, request, s, d):
        """加一支手機。碼只在這個回應裡出現一次。"""
        uid = s['uid']
        self._room_for(uid, 'publish')
        name, secret = self.accounts.new_key(uid, 'publish', d.get('label') or '手機')
        try:
            await self.engine.applier.apply()
        except NotApplied:                        # 沒生效就不給，也不留下一把沒人知道的碼
            self.accounts.revoke(uid, name)
            raise
        self.engine.note(uid, 'device', name=name)
        return {'name': name, **self._phone_setup(uid, name, secret, self.accounts.new_phone_code(uid, name))}

    def _room_for(self, uid, kind):
        if sum(k['kind'] == kind for k in self.accounts.keys(uid)) >= MOST[kind]:
            raise Refused('toomany', 409)

    def _phone_setup(self, uid, name, secret, code):
        """連線要用的幾個值，匯入的連結由網頁來組（apps.js）。

        同一把碼，用一個或兩個網路都可以，差別只在連到哪裡。兩種都給，在網頁上換來換去時不用重新產生。
        """
        c, ch, region = self.conf, self.engine.channel(uid), self.core.val('SELECT region FROM users WHERE id=?', uid)
        host = f"{ch['code']}.{c.in_suffix}"
        return {
            'srt': {'url': f'srt://{host}:{c.srt_port}', 'streamid': f"publish:live/{ch['code']}:{name}:{secret}",
                    'passphrase': self.vault.open(ch['pub_pass'], f'{uid}:pub'), 'latency': 3000},
            'bond': f'srtla://{host}:{c.bond_port}', 'web': self.accounts.link('phone', code, region),
            'backup': f"rtmps://{c.node_host}:{c.rtmps_port}/live/{ch['code']}?user={name}&pass={secret}" if c.rtmps_open else None}

    async def revoke(self, request, s, d):
        """作廢：資料庫 → 設定檔生效 → 踢線。全部做完才回答「已作廢」。"""
        name = str(d.get('name', ''))
        gone = self.accounts.revoke(s['uid'], name)
        if gone[name] == 'loc':                   # 停止分享的意思：手邊的位置也馬上丟掉
            self.extras.places.of(s['uid']).clear()
        self.engine.close(s['uid'])               # 那支手機的網頁也登出了
        self.engine.note(s['uid'], 'revoke', kind=gone[name])
        streaming = [n for n, kind in gone.items() if kind in ('publish', 'read')]
        if streaming:
            try:
                await self.engine.applier.apply()
            except NotApplied:                    # 碼已經作廢，只是還沒生效。之後會在背景踢線
                self.engine.spawn(self.engine.kick_later(streaming))
                raise
        for n in streaming:
            await self.engine.api.kick(lambda c, n=n: c.user == n)
            self.engine.spawn(self.engine.kick_key(n))

    async def obs(self, request, s, d):
        """加一台電腦：拉畫面的網址、控制頁、浮層。瀏覽器拿這幾個值填進場景檔，碼只在這個回應裡出現一次。

        watch：只是想在電腦上看手機的畫面。只給拉畫面的網址，不改直播方式，所以直播中也可以加。
        agent：只補一個控制頁。不改直播方式，也不動其他的碼，所以直播中也可以。
        via：電腦連不上 Twitch。多給一個 OBS 送回來用的網址；線路遠、掉包多，所以兩邊的緩衝都放大到 2 秒。
        """
        uid, watch, via, label = s['uid'], d.get('watch') is True, d.get('via') is True, d.get('label') or '電腦'
        ch, region = self.engine.channel(uid), self.core.val('SELECT region FROM users WHERE id=?', uid)
        if d.get('agent') is True:
            self._room_for(uid, 'agent')
            name, secret = self.accounts.new_key(uid, 'agent', label)
            self.engine.note(uid, 'agent', name=name)
            return {'name': name, 'agent': self.accounts.link('agent', secret, region)}
        if ch['air'] != 'off' and not watch:
            raise Refused('onair', 409)
        self._room_for(uid, 'read')
        keys = {'read': self.accounts.new_key(uid, 'read', label)} if watch else self.accounts.new_computer(uid, label, back=via)
        name, secret = keys['read']
        try:
            if watch:
                await self.engine.applier.apply()
            else:
                await self.engine.choose(uid, 'via' if via else 'obs', back=True)
        except (NotApplied, Refused):
            self.accounts.revoke(uid, name)
            raise
        self.engine.note(uid, 'computer', name=name)
        phrase = self.vault.open(ch['read_pass'], f'{uid}:read')

        def srt(does, key, latency):              # 給 OBS（ffmpeg）用的，latency 的單位是微秒
            return (f"srt://{ch['code']}.{self.conf.in_suffix}:{self.conf.srt_port}?streamid={does}/{ch['code']}:{key[0]}:{key[1]}"
                    f'&passphrase={phrase}&latency={latency}')
        pull = srt('read:live', keys['read'], 2_000_000 if via else 500_000)
        if watch:
            return {'name': name, 'pull': pull}
        return {
            'name': name, 'level': 5 if d.get('full') is not False else 4, 'pull': pull, 'push': srt('publish:prog', keys['publish'], 2_000_000) if via else None,
            'agent': self.accounts.link('agent', keys['agent'][1], region), 'overlay': self.accounts.link('overlay', keys['overlay'][1], region)}

    # ── 功能、浮層、定位 ──

    async def features(self, request, s, d):
        uid, place = s['uid'], self.extras.places.of(s['uid'])
        linked = any(k['kind'] == 'loc' for k in self.accounts.keys(uid))
        return {
            'features': features.load(self.store.user(uid)), 'items': self.extras.overlay.picture(uid)['items'],
            'cities': CITIES, 'follow': self.extras.twitch.state(uid),
            'loc': {'linked': linked, 'share': self.store.setting(uid, 'share', True), 'secs': now() - place.last[0] if place.last else None,
                    'china': place.china or self.store.setting(uid, 'china', False), 'home': bool(self.store.setting(uid, 'home'))}}

    async def feature(self, request, s, d):
        name = d.pop('name', '')
        return features.save(self.store.user(s['uid']), name if isinstance(name, str) else '', d)

    async def alert(self, request, s, d):
        """送一則測試通知到畫面上。"""
        self.extras.chat.show(s['uid'], {'kind': 'test'})

    async def follow(self, request, s, d):
        """連接 Twitch 帳號，才拿得到追隨的通知。"""
        does = {'start': self.extras.twitch.ask, 'stop': self.extras.twitch.stop}.get(str(d.get('do')))
        if not does:
            raise Refused('value')
        await does(s['uid'])
        return self.extras.twitch.state(s['uid'])

    async def overlay(self, request, s, d):
        """浮層的網址。只能讀這個人的浮層，不能改任何東西。"""
        uid = s['uid']
        self._room_for(uid, 'overlay')
        name, secret = self.accounts.new_key(uid, 'overlay', d.get('label') or '畫面資訊')
        return {'name': name, 'url': self.accounts.link('overlay', secret, self.core.val('SELECT region FROM users WHERE id=?', uid))}

    async def loc(self, request, s, d):
        """連接手機定位：做成 OwnTracks 的設定連結，點一下就設定好。"""
        uid = s['uid']
        if self.store.setting(uid, 'china', False):
            raise Refused('china', 409)
        self._room_for(uid, 'loc')
        name, secret = self.accounts.new_key(uid, 'loc', d.get('label') or '手機定位')
        self.store.keep(uid, 'share', True)
        url = f'https://{self.conf.live_host}/loc'
        setup = {'_type': 'configuration', 'mode': 3, 'url': url, 'auth': True, 'username': name, 'password': secret,
                 'monitoring': 2, 'locatorInterval': 15, 'locatorDisplacement': 0}
        inline = base64.b64encode(json.dumps(setup, separators=(',', ':')).encode()).decode()
        return {'name': name, 'link': 'owntracks:///config?inline=' + quote(inline, safe=''), 'url': url, 'user': name, 'pass': secret}

    async def share(self, request, s, d):
        """停止分享：手邊的位置馬上清掉，之後送來的也不收。"""
        if not isinstance(d.get('on'), bool):
            raise Refused('value')
        self.store.keep(s['uid'], 'share', d['on'])
        if not d['on']:
            self.extras.places.of(s['uid']).clear()

    async def home(self, request, s, d):
        """把現在的位置設成隱私區。"""
        if not self.extras.places.mark(s['uid']):
            raise Refused('noplace', 409)

    async def socket(self, request):
        """狀態的即時更新。只推自己的，沒有頻道參數。"""
        self._same_origin(request)
        s = self._session(request)
        if s['state'] != 'active':
            raise Refused('guest', 403)
        uid = s['uid']
        if len(self.engine.listeners.get(uid, ())) >= 10:
            raise Refused('toomany', 429)
        ws = web.WebSocketResponse(heartbeat=25, max_msg_size=4096)
        await ws.prepare(request)
        q, reader, getter = self.engine.listen(uid), asyncio.ensure_future(self._drain(ws)), None
        try:
            await ws.send_json(self._hello(uid))
            while not ws.closed:
                getter = asyncio.ensure_future(q.get())
                await asyncio.wait({getter, reader}, return_when=asyncio.FIRST_COMPLETED)
                if reader.done():
                    break
                message = getter.result()
                if message is None:               # 帳號停用、登出、換密碼
                    await ws.close(code=4001)
                    break
                await ws.send_json(message)
        except (ConnectionError, Refused):
            pass
        finally:
            self.engine.unlisten(uid, q)
            for task in filter(None, (reader, getter)):
                task.cancel()
        return ws

    async def maps(self, request):
        """有哪幾份地圖資料、各自涵蓋哪裡（西、南、東、北）。範圍寫在檔頭，單位是一千萬分之一度；檔案不完整的不列出來。"""
        self.accounts.by_key('overlay', request.headers.get('X-Code', ''))
        found = []
        for f in sorted(self.conf.tiles.glob('*.pmtiles')):
            with open(f, 'rb') as part:
                head = part.read(127)
            if TILE.fullmatch(f.name) and len(head) == 127 and head.startswith(b'PMTiles\x03'):
                found.append([f.name, *(n / 1e7 for n in struct.unpack_from('<4i', head, 102))])
        return answer(found)

    async def tiles(self, request):
        """地圖資料，一個檔 60 到 250 MB，瀏覽器一小段一小段拿。要有浮層碼，一次最多 4 MB：整個檔拿走的話，會跟直播搶頻寬。"""
        self.accounts.by_key('overlay', request.headers.get('X-Code', ''))
        name = request.match_info['name']
        if not TILE.fullmatch(name) or not (self.conf.tiles / name).is_file():
            raise web.HTTPNotFound
        piece = PIECE.fullmatch(request.headers.get('Range', ''))
        if not piece or not 0 <= int(piece[2]) - int(piece[1]) < 4 << 20:
            raise Refused('range', 416)
        return web.FileResponse(self.conf.tiles / name, headers={'Cache-Control': 'private, max-age=86400'})

    async def _drain(self, ws):
        async for m in ws:
            if m.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                break

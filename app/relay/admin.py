"""管理頁：另一個埠，前面有 Cloudflare Access，這裡再驗一次 Access 的 JWT。

看得到：暱稱、Email、在不在播、流量、播出方式、在哪台機器，還有申請直播時填的內容。
看不到：推流碼、平台金鑰、位置、功能設定。只能重設或停用。
"""
import base64
import json
import time

import aiohttp
from aiohttp import web
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.hashes import SHA256

from . import __version__
from .accounts import clean
from .errors import Refused
from .mail import Codes, address
from .mtx import NotApplied
from .oops import ADMIN, Oops
from .oops import KEY as OOPS
from .turnstile import Turnstile
from .web import answer, body, errors, security_headers

SLOTS = 10               # 名額最多可以開到幾個。線路分給使用者的有 42 Mbps，再多就算不同時直播也太擠
GUESTS = 200             # 只註冊的人，最多列出幾位。註冊不限制人數，這一頁每 5 秒就重新讀一次，不能全部都送


def _b64(text):
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


class Access:
    """驗證 Cloudflare Access 簽的 JWT：簽章、發行者、對象、期限、email 都要對。"""

    def __init__(self, conf, fetch=None):
        self.issuer = f'https://{conf.access_team}.cloudflareaccess.com'
        self.aud, self.email = conf.access_aud, conf.admin_email.lower()
        self.ready = bool(conf.access_team and conf.access_aud and conf.admin_email)
        self._fetch, self._keys, self._at = fetch or self._download, {}, -1e9

    async def _download(self):
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as http:
            async with http.get(f'{self.issuer}/cdn-cgi/access/certs') as r:
                r.raise_for_status()
                return await r.json(content_type=None)

    async def _key(self, kid):
        # 金鑰會輪替：沒看過的 kid 就重抓，但一分鐘最多一次
        if kid not in self._keys and time.monotonic() - self._at > 60 or time.monotonic() - self._at > 3600:
            self._at = time.monotonic()
            found = {}
            for k in (await self._fetch()).get('keys', []):
                if k.get('kty') == 'RSA':
                    n, e = (int.from_bytes(_b64(k[f])) for f in ('n', 'e'))
                    found[k['kid']] = rsa.RSAPublicNumbers(e, n).public_key()
            self._keys = found
        return self._keys.get(kid)

    async def check(self, jwt):
        if not self.ready:
            raise Refused('noaccess', 503)
        try:
            head, payload, sig = jwt.split('.')
            header, claims = json.loads(_b64(head)), json.loads(_b64(payload))
            if header.get('alg') != 'RS256':
                raise ValueError
            key = await self._key(header.get('kid'))
            if key is None:
                raise ValueError
            key.verify(_b64(sig), f'{head}.{payload}'.encode(), padding.PKCS1v15(), SHA256())
            aud = claims.get('aud')
            t = time.time()
            good = (claims.get('iss') == self.issuer and self.aud in (aud if isinstance(aud, list) else [aud])
                    and claims['exp'] > t - 30 and claims.get('nbf', 0) < t + 30
                    and str(claims.get('email', '')).lower() == self.email)
        except (ValueError, KeyError, TypeError, AttributeError, InvalidSignature):
            good = False
        except (aiohttp.ClientError, TimeoutError):
            raise Refused('noaccess', 503) from None
        if not good:
            raise Refused('access', 403)


class Admin:
    """trusted=True 只用在容器裡面的 Unix socket，給 ctl 用。Cloudflare 掛掉時，還能從主機管理。"""

    def __init__(self, conf, store, accounts, engine, extras, files, access, trusted=False):
        self.conf, self.store, self.core, self.accounts = conf, store, store.core, accounts
        self.engine, self.extras, self.files, self.access, self.trusted = engine, extras, files, access, trusted
        self.origin, self.turnstile, self.mail = f'https://{conf.admin_host}', Turnstile(conf), accounts.mail
        self.headers = security_headers('')

    def app(self):
        app = web.Application(middlewares=[errors, self.gate], client_max_size=16 * 1024)
        app[OOPS] = Oops(self.files, ADMIN)
        app.on_response_prepare.append(self._add_headers)
        app.router.add_get('/api/state', self.state)
        for name in ('invite', 'again', 'reset', 'disable', 'delete', 'quota', 'pause', 'join', 'approve', 'refuse', 'bar'):
            app.router.add_post(f'/api/{name}', self._post(getattr(self, name)))
        app.router.add_get('/{path:.*}', self.files.serve)
        return app

    async def _add_headers(self, request, response):
        for k, v in self.headers.items():
            response.headers.setdefault(k, v)
        response.headers.pop('Server', None)

    @web.middleware
    async def gate(self, request, handler):
        if not self.trusted:
            await self.access.check(request.headers.get('Cf-Access-Jwt-Assertion', ''))
            if request.method != 'GET' and request.headers.get('Origin') != self.origin:
                raise Refused('origin', 403)
        return await handler(request)

    def _post(self, fn):
        async def handler(request):
            return answer(await fn(await body(request)) or {'ok': True})
        return handler

    def _who(self, d, *states):
        uid = d.get('who')
        row = self.core.one('SELECT id,nick,state,region FROM users WHERE id=?', uid) if type(uid) is int else None
        if not row or (states and row['state'] not in states):
            raise Refused('gone', 404)
        return row

    async def state(self, request):
        users, busy, asks = [], {}, {a['user_id']: {k: a[k] for k in ('at', 'twitch', 'about', 'contact', 'answer', 'reason')} for a in self.core.all('SELECT * FROM asks')}
        for u in self.core.all('SELECT u.id,u.nick,u.state,u.region,u.email,c.* FROM users u JOIN channels c ON c.user_id=u.id ORDER BY u.id'):
            live = self.engine.live(u)
            on = u['air'] == 'on' and u['state'] == 'active'
            # 線路的速度和防火牆的上限都是單向的，進和出分開算，所以只算送進來的：手機的，和 OBS 送回來的
            busy[u['node_id']] = busy.get(u['node_id'], 0) + sum(x.kbps for x in (live, live.prog) if x.since is not None)
            users.append({
                'who': u['id'], 'nick': u['nick'], 'email': u['email'], 'state': u['state'], 'region': u['region'], 'node': u['node_id'], 'mode': u['mode'],
                'on': on, 'phone': live.since is not None, 'drops': self.engine.drops(u), 'barred': u['barred'], 'used': self.engine.month(u['id']), 'quota_gb': u['quota_gb'],
                'last': self.store.user(u['id']).val('SELECT max(started_at) FROM lives'), 'ask': asks.get(u['id'])})
        # 等審核的一個都不能少，其他的列出最近用過的
        guests = self.core.all("""SELECT id,login,email,created_at,seen_at FROM users WHERE state='guest' AND (id IN (SELECT user_id FROM asks WHERE answer='')
            OR id IN (SELECT id FROM users WHERE state='guest' ORDER BY seen_at DESC, id DESC LIMIT ?)) ORDER BY id DESC""", GUESTS)
        came = {actor: net.split(' ')[0] if ' ' in net else '' for actor, net in self.core.all(       # 只查列出來的這些人：人很多的時候，紀錄有好幾萬筆
            f"SELECT actor,net FROM audit_log WHERE action='join' AND actor IN ({','.join('?' * len(guests))})", *(f"u{g['id']}" for g in guests))}
        return answer({
            'users': users, 'paused': self.store.get('paused') == '1',
            'guests': [{'who': g['id'], 'login': g['login'], 'email': g['email'], 'at': g['created_at'], 'seen': g['seen_at'], 'country': came.get(f"u{g['id']}", ''), 'ask': asks.get(g['id'])}
                       for g in guests],
            'more': self.core.val("SELECT count(*) FROM users WHERE state='guest'") - len(guests),
            'join': {'on': self.store.get('join') == '1', 'lack': self._lack(), 'link': f'https://{self.conf.live_host}/',
                     'letters': [len(self.accounts.codes.recent('join')), Codes.MOST['join']], 'slots': self.accounts.slots(), 'most': SLOTS,
                     'contact': self.store.get('contact', ''), 'reply': self.conf.mail_reply,
                     'notice': self.store.get('notice', ''), 'owner': self.conf.owner if self.mail.ready else ''},
            'mail': self.mail.bad and {'at': self.mail.bad[0], 'why': self.mail.bad[1]},
            'nodes': [{'id': n['id'], 'line_mbps': self.conf.line_mbps, 'cap_mbps': n['cap_mbps'], 'mbps': round(busy.get(n['id'], 0) / 1000, 1), 'ok': not self.engine.down}
                      for n in self.core.all('SELECT * FROM nodes ORDER BY id')],
            'version': __version__, 'build': self.files.build, 'config': {'ok': self.engine.applier.ok},
            'backup': int(self.store.get('backup_at', 0)) or None})

    # ── 註冊和審核 ──

    def _lack(self):
        """要開放註冊，還少了什麼。沒有 Cloudflare 的驗證，程式就可以一直註冊；不能寄信，就不知道 Email 是不是本人的。"""
        return 'nohuman' if not self.turnstile.asks() else 'nomail' if not self.mail.ready else ''

    async def join(self, d):
        """開不開放註冊、最多幾個人能直播、別人怎麼聯絡站長、申請的通知寄到哪裡。"""
        on, slots, contact, notice = (d.get(k) for k in ('on', 'slots', 'contact', 'notice'))
        if on is not None:
            if on and self._lack():
                raise Refused(self._lack(), 409)
            self.store.put('join', int(on is True))
            self.store.audit('admin', 'open' if on is True else 'close')
        if slots is not None:
            if not isinstance(slots, int) or isinstance(slots, bool) or not 1 <= slots <= SLOTS:
                raise Refused('slots')
            self.store.put('slots', slots)
            self.store.audit('admin', f'slots {slots}')
        if contact is not None:
            self.store.put('contact', clean(contact, 100, 'contact') if str(contact).strip() else '')
        if notice is not None:                    # 先寄一封過去，寄得到才換。不然打錯字的話，以後都收不到通知
            to = address(notice) if str(notice).strip() else ''
            await self.mail.send(to or self.conf.owner, 'tw', 'notice', link=f'https://{self.conf.admin_host}/')
            self.store.put('notice', to)
            self.store.audit('admin', 'notice')

    async def approve(self, d):
        """讓對方可以直播：只註冊的人（不一定要先申請），或是之前暫停的人。"""
        u = self._who(d, 'guest', 'invited', 'active')
        if u['state'] == 'guest':
            self.accounts.approve(u['id'], d.get('region', 'out'))
        else:
            self.accounts.unbar(u['id'])
        self.store.audit('admin', 'approve', f"u{u['id']}")
        self.accounts.answered(u['id'], 'yes')
        self.engine.applier.poke()                # 新的頻道放進設定檔

    async def refuse(self, d):
        u = self._who(d, 'guest')
        self.accounts.refuse(u['id'], d.get('reason', ''))
        self.store.audit('admin', 'refuse', f"u{u['id']}")
        self.accounts.answered(u['id'], 'no')

    async def bar(self, d):
        """先暫停一個人的直播：正在播的結束，手機和 OBS 都連不上。帳號、設定和連線碼都留著，approve 就能恢復。"""
        u = self._who(d, 'invited', 'active')
        self.accounts.bar(u['id'], d.get('reason', ''))
        self.store.audit('admin', 'bar', f"u{u['id']}")
        self.accounts.answered(u['id'], 'stop')
        await self._halt([ch for ch in self.engine.channels() if ch['user_id'] == u['id']])

    # ── 使用者 ──

    async def invite(self, d):
        region = d.get('region', 'out')
        uid, code = self.accounts.invite(d.get('nick', ''), region)
        self.store.audit('admin', 'invite', f'u{uid}')
        return {'who': uid, 'link': self.accounts.link('invite', code, region)}

    async def again(self, d):
        """重新邀請，或給重設密碼的連結。"""
        u = self._who(d, 'invited', 'active', 'guest')
        kind, code = self.accounts.reinvite(u['id'])
        self.store.audit('admin', kind, f"u{u['id']}")
        return {'kind': kind, 'link': self.accounts.link(kind, code, u['region'])}

    async def reset(self, d):
        """整個頻道重設：所有的碼和兩把 passphrase 都換掉。MediaMTX 會自己踢掉這個頻道，不影響別人。"""
        u = self._who(d, 'active')
        self.accounts.renew(u['id'])
        await self.engine.applier.apply()
        self.engine.note(u['id'], 'renewed')
        self.store.audit('admin', 'reset', f"u{u['id']}")

    async def disable(self, d):
        u = self._who(d, 'invited', 'active')
        code = self.core.val('SELECT code FROM channels WHERE user_id=?', u['id'])
        self.accounts.disable(u['id'])
        self.engine.close(u['id'])
        self.extras.forget(u['id'])
        self.store.audit('admin', 'disable', f"u{u['id']}")
        try:
            await self.engine.applier.apply()
        finally:                                  # 就算設定檔還沒換上去，也先踢線；背景會繼續試
            await self.engine.kick_channel(code)

    async def delete(self, d):
        """當天就刪掉那個人的檔案和所有碼。稽核紀錄只留代號。能直播的要先停用，才會先踢線。"""
        u = self._who(d, 'disabled', 'guest')
        self.engine.forget(u['id'])
        self.extras.forget(u['id'])
        self.store.forget(u['id'])
        self.store.audit('admin', 'delete', f"u{u['id']}")

    async def quota(self, d):
        u, gb = self._who(d, 'invited', 'active', 'disabled'), d.get('gb')
        if not isinstance(gb, int) or isinstance(gb, bool) or not 1 <= gb <= 5000:
            raise Refused('value')
        self.engine.set(u['id'], quota_gb=gb)
        self.store.audit('admin', f'quota {gb}', f"u{u['id']}")

    async def pause(self, d):
        """全部暫停：不收流、不轉推。帳號和網站照常。OBS 自己送到 Twitch 的人，這裡停不掉，只是沒有手機的畫面。"""
        on = d.get('on') is True
        self.store.put('paused', int(on))
        self.store.audit('admin', 'pause' if on else 'resume')
        await self._halt(self.engine.channels() if on else [])

    async def _halt(self, channels):
        """這幾個頻道不能播了：結束直播，再換上沒有它們的設定檔，手機和 OBS 就會斷線。"""
        for ch in channels:
            if ch['air'] != 'off' and ch['mode'] != 'obs':
                self.engine.spawn(self.engine.do(ch['user_id'], 'stop', 'paused'))
        try:
            await self.engine.applier.apply()
        except NotApplied:
            raise Refused('notlive', 503) from None

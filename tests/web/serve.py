"""瀏覽器測試用的網站：真的後端、真的網頁、真的時間。只有手機、Twitch、天氣是假的。在 app 的映像裡跑。

8443 是使用者的網站，8444 是管理頁（憑證是自己簽的），8080 收測試程式的指令：POST {"do": 名稱, …}。
"""
import asyncio
import datetime
import json
import logging
import shutil
import ssl
import struct
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

sys.path.insert(0, str(Path(__file__).parent.parent / 'unit'))
from support import GOOD, KEY, MAIL_TOKEN, PAGES, Conn, FakeTwitch, Files, Maker, Phone, Site, World, engine, live, obs  # noqa: E402

HOME = (25.0478, 121.5170)       # 台北車站，公開的地標


def certificate(folder):
    key, name, t = ec.generate_private_key(ec.SECP256R1()), x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'irl.test')]), datetime.datetime.now(datetime.UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1)
            .not_valid_before(t - datetime.timedelta(1)).not_valid_after(t + datetime.timedelta(2))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName('*.irl.test')]), False).sign(key, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    (folder / 'tls.pem').write_bytes(key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()) + cert.public_bytes(pem))
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(folder / 'tls.pem')
    return tls


def tiny_map():
    """最小的 PMTiles：全世界只有一塊圖磚，整塊都是水。看地圖有沒有照規矩來拿圖資就夠了。"""
    def varint(n):
        out = bytearray()
        while n > 127:
            out.append(n & 127 | 128)
            n >>= 7
        return bytes(out) + bytes([n])

    def field(no, data):
        return varint(no << 3 | 2) + varint(len(data)) + data
    corners = b''.join(varint(n << 1 ^ n >> 31) if i in (1, 2, 4, 5, 6, 7, 8, 9) else varint(n) for i, n in enumerate([9, 0, 0, 26, 4096, 0, 0, 4096, -4096, 0, 15]))
    shape = varint(3 << 3) + varint(3) + field(4, corners)
    tile = field(3, field(1, b'water') + field(2, shape) + varint(5 << 3) + varint(4096) + varint(15 << 3) + varint(2))
    folder, meta = b''.join(map(varint, (1, 0, 1, len(tile), 1))), b'{}'
    at = 127
    head = b'PMTiles\x03' + struct.pack('<11Q', at, len(folder), at + len(folder), len(meta), 0, 0, at + len(folder) + len(meta), len(tile), 1, 1, 1)
    head += bytes([1, 1, 1, 1, 0, 0]) + struct.pack('<4i', -1800000000, -850000000, 1800000000, 850000000) + bytes([0]) + struct.pack('<2i', 0, 0)
    return head + folder + meta + tile


def color(yuv, w, h, x, y):
    """影片畫素的某一點：(Y, U, V)。"""
    half = y // 2 * (w // 2) + x // 2
    return yuv[y * w + x], yuv[w * h + half], yuv[w * h * 5 // 4 + half]


def bmp(yuv, w, h):
    """縮小八倍，做成瀏覽器打得開的圖。正式的那一張是 ffmpeg 做的 JPEG。"""
    out = bytearray()
    for y in range(h - 8, -1, -8):
        for x in range(0, w // 32 * 32, 8):
            a, u, v = color(yuv, w, h, x, y)
            a, u, v = 1.1644 * (a - 16), u - 128, v - 128
            out += bytes(max(0, min(255, round(c))) for c in (a + 2.1124 * u, a - .2132 * u - .5329 * v, a + 1.7927 * v))
    return b'BM' + struct.pack('<IIIIiiHHIIiiII', 54 + len(out), 0, 54, 40, w // 32 * 4, h // 8, 1, 24, 0, len(out), 2835, 2835, 0, 0) + out


class Shaky(Files):
    """網路很差：指定的檔案，前幾次載不到。快取照正式的網域那樣：Cloudflare 會把程式和樣式的 no-cache 改成 4 小時。"""
    broken = {}

    async def serve(self, request):
        name = request.path.rsplit(f'/{self.build}/')[-1]
        if self.broken.get(name):
            self.broken[name] -= 1
            return web.Response(status=503)
        r = await super().serve(request)
        if name.endswith(('.js', '.css', '.svg')) and 'no-cache' in r.headers['Cache-Control']:
            r.headers['Cache-Control'] = 'max-age=14400'
        return r


class Stage(World):
    clock = property(lambda self: time.time(), lambda self, value: None)      # 單元測試用假的時鐘，這裡用真的

    def pages(self):
        web_ = self.conf.web
        return Shaky(PAGES, web_ / 'site', web_ / 'shared', host=self.conf.live_host), Files({'/': 'index.html'}, web_ / 'admin', web_ / 'shared')

    def put(self, **values):
        for k, v in values.items():
            object.__setattr__(self.conf, k, v)

    async def test_serve(self):
        obs.WAIT, engine.ARRIVE, live.ARRIVE = 5, 15, 15      # 真的頁面沒有假的那麼快
        # 瀏覽器會先多開幾條連線，沒握手完就關掉。正式環境的 TLS 是 Cloudflare 和 Caddy 做的，後端看不到這種
        logging.getLogger('asyncio').addFilter(lambda r: 'transport creation' not in r.getMessage())
        self.forced, self.tls = {}, certificate(self.root)
        (self.root / 'tiles').mkdir()
        (self.root / 'tiles/taiwan.pmtiles').write_bytes(tiny_map())
        outside = web.Application()
        outside.router.add_get('/weather', self.weather)
        outside.router.add_get('/city', self.city)
        outside.router.add_get('/irc', self.irc)
        outside.router.add_post('/siteverify', self.siteverify)
        at = f'127.0.0.1:{await self._listen(outside)}'
        (self.root / 'turnstile.key').write_text('0x4TestSecretKey')
        self.put(max_users=50, tiles=self.root / 'tiles', weather_url=f'http://{at}/weather', city_url=f'http://{at}/city', chat_url=f'ws://{at}/irc',
                 turnstile_url=f'http://{at}/siteverify', turnstile_key=self.root / 'turnstile.key')
        await self.mailing()
        self.accounts.codes._clock, self.accounts.codes.NEAR = time.monotonic, dict.fromkeys(self.accounts.codes.NEAR, 99)       # 測試的人都從同一個地方來
        self.twitch, self.extras.twitch.PACE = FakeTwitch(keep=600), 1
        self.put(**self.twitch.conf(f'127.0.0.1:{await self._listen(self.twitch.app())}'))
        self.maker, self.rooms, self.cut, self.alone, self.back, self.hole, self.stuck = Maker(self, bmp), set(), set(), set(), {}, None, []
        await self.do_up()
        orders = web.Application()
        orders.router.add_post('/', self.order)
        for app, port, tls in (self.admin_app(trusted=True), 8444, self.tls), (orders, 8080, None):
            runner = web.AppRunner(app, access_log=None, shutdown_timeout=.1)
            await runner.setup()
            await web.TCPSite(runner, '0.0.0.0', port, ssl_context=tls).start()
        print('ready', flush=True)
        async with asyncio.TaskGroup() as g:
            for work in self.engine.run(), self.extras.run(), self.media(), self.report():
                g.create_task(work)

    async def media(self):
        """MediaMTX 的替身：手機每秒送一次資料，OBS 在串流就把畫面送回來，開播時就說 Twitch 收到了。"""
        sent = 0
        while True:
            sent += 5000 * 125
            for p in self.phones:
                p.second()
            conns = [p.conn() for p in self.phones]
            for ch in self.engine.channels():
                uid, code, pc = ch['user_id'], ch['code'], self.engine.obs.get(ch['user_id'])
                self.api.sent[f'out/{code}'] = self.forced.get(uid) or ('forwarding' if ch['air'] != 'off' and ch['mode'] != 'obs' else 'idle'), sent
                if (uid in self.alone or pc and pc.alive) and any(c.path == f'live/{code}' for c in conns):
                    conns.append(Conn('srt', f'read-{uid}', 'read', f'live/{code}', 'o1', False, 0, sent, rtt=12.0, resent=.1, wait=2000 if ch['mode'] == 'via' else 500))
                conns += self.program(uid, f'prog/{code}', uid in self.alone or pc and pc.alive and pc.streaming)
            self.api.list = conns
            self.api.list = conns + self.writers()
            await asyncio.sleep(1)

    def program(self, uid, path, streaming):
        """電腦打不開 Twitch：OBS 送回來的畫面。它加電腦的時候有拿到地址，也正在串流，網路也通，才會有。"""
        name = self.store.core.val("SELECT name FROM keys WHERE user_id=? AND kind='publish' AND bundle!='' AND revoked_at IS NULL", uid)
        if not name or not streaming or uid in self.cut or path not in self.config():
            self.back.pop(uid, None)
            return []
        n, rx = self.back.setdefault(uid, [time.time(), 0])
        self.back[uid][1] += 4500 * 125
        self.api.track[path] = GOOD
        return [Conn('srt', f'prog-{n}', 'publish', path, name, False, rx, 0, 60.0, (0, 0, rx // 1316), wait=2000)]

    async def report(self):
        """後端寫的錯誤印出來，測試程式會看。"""
        while True:
            while self.logged:
                print('log', self.logged.pop(0), flush=True)
            await asyncio.sleep(.2)

    # ── 假的外部服務 ──

    async def weather(self, request):
        return web.json_response({'current': {'temperature_2m': 28.4, 'weather_code': 2, 'is_day': 1}})

    async def city(self, request):
        return web.json_response({'address': {'city': '台北市'}})

    async def siteverify(self, request):
        good, action, *_ = [*(await request.post())['response'].split(' '), '']      # 假的權杖長這樣：good login 1。後面兩個是網頁說的動作和第幾次
        return web.json_response({'success': True, 'action': action, 'hostname': 'live.irl.test'} if good == 'good' else {'success': False, 'error-codes': ['invalid-input-response']})

    async def irc(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.rooms.add(ws)
        async for m in ws:
            if m.data.startswith('JOIN'):
                for who, text in ('路人甲', '今天去哪裡？'), ('Mei', '<img src=x onerror=alert(1)>'), ('阿寬', '這條街看起來好好吃'):
                    await ws.send_str(f'@display-name={who};mod=0 :x!x@x.tmi.twitch.tv PRIVMSG #x :{text}\r\n')
        return ws

    # ── 測試程式的指令 ──

    async def order(self, request):
        d = await request.json()
        out = await getattr(self, 'do_' + d.pop('do'))(**d)
        return web.json_response(out or {}, dumps=lambda x: json.dumps(x, ensure_ascii=False))

    async def do_up(self):
        if self.hole:
            self.hole.close()                     # 已經卡住的那些，還是卡著
            self.hole = None
        self.front = web.AppRunner(self.site.app(), access_log=None, shutdown_timeout=.1)
        await self.front.setup()
        await web.TCPSite(self.front, '0.0.0.0', 8443, ssl_context=self.tls).start()

    async def do_down(self, silent=False):
        """使用者的網站整個連不到。silent：不是馬上說連不到，是送出去就沒有回音，連線一直卡著。"""
        await self.front.cleanup()
        if silent:
            self.hole = await asyncio.start_server(lambda r, w: self.stuck.append(w), '0.0.0.0', 8443)

    async def do_human(self, on, spare=20):
        """登入頁要不要有 Cloudflare 的驗證。spare：沒有通過的還可以登入幾次。哪些來源可以放程式，網站啟動時就決定了，所以要重來。"""
        await self.do_down()
        self.put(turnstile='0x4TestSiteKey' if on else '')
        self.site = Site(self.conf, self.store, self.vault, self.accounts, self.engine, self.extras, self.proxies, self.files)
        self.site.turnstile.SPARE = spare
        await self.do_up()

    async def do_mail(self, on, closed=False):
        """中繼站能不能寄信。closed：都設定好了，可是寄信的伺服器現在不肯寄。"""
        self.post.closed = closed
        if on:
            self.conf.mail_key.write_text(MAIL_TOKEN)
        else:
            self.conf.mail_key.unlink(missing_ok=True)

    async def do_letter(self, to):
        """最近寄到這個信箱的那一封：主旨和驗證碼。同一個信箱本來要隔一分鐘才能再寄，這裡讓它馬上可以。"""
        await self.delivered()
        self.accounts.codes._sent.clear()
        return {'title': self.post.to(to)[-1]['Subject'], 'code': self.post.code(to), 'count': len(self.post.to(to))}

    async def do_entered(self):
        """最近一次登入、註冊或重設密碼是怎麼進來的，有沒有通過驗證。"""
        return {'how': self.store.core.val("SELECT action FROM audit_log WHERE action LIKE 'login%' OR action IN ('join','forgot') ORDER BY id DESC")}

    async def do_guest(self, name, **ask):
        """自己註冊、還不能直播的人。ask 有給就是已經申請了：twitch、about、contact。回傳登入用的 cookie。"""
        uid = await self.accounts.join(name, 'correct horse battery', f'{name}@irl.test')
        self.store.audit(f'u{uid}', 'join', net='TW 203.0.113.x')
        if ask:
            self.accounts.ask(uid, ask['twitch'], ask['about'], ask['contact'], 'tw')
        return {'cookie': self.accounts.open_session(uid), 'who': uid}

    async def do_break(self, name, times=1):
        Shaky.broken[name] = times

    async def do_update(self):
        """更新到下一版：字換了，檔案之間互相匯入的名稱也換了，所以新的和舊的混在一起就打不開。"""
        new = self.root / 'next'
        shutil.copytree(self.conf.web, new)
        for f in new.glob('s*/*.js'):
            text = f.read_text(encoding='utf-8')
            for old, now in ('直播順暢', '直播很順'), ('through', 'passing'), ('headline', 'bigline'):
                text = text.replace(old, now)
            f.write_text(text, encoding='utf-8')
        await self.do_down()
        self.site.files = Shaky(PAGES, new / 'site', new / 'shared')
        await self.do_up()

    async def do_said(self, line):
        """Twitch 聊天室多了一行，每個人的都有。"""
        for ws in self.rooms:
            if not ws.closed:
                await ws.send_str(line + '\r\n')

    async def do_pixels(self, at):
        """最近一次上傳的圖片：大小，和這幾個位置的顏色。"""
        w, h = self.maker.asked[-1]
        return {'size': [w, h], 'colors': [color(self.maker.last, w, h, *p) for p in at]}

    async def do_invite(self, nick):
        return (await self.admin('invite', nick=nick))[1]

    async def do_user(self, name, nick='小明', key=True, tried=True, region='out', **channel):
        """已經設定好的使用者。回傳登入用的 cookie。"""
        f = await self.user(name, key=KEY if key else None, tried=tried)
        self.store.core.run('UPDATE users SET nick=?, region=? WHERE id=?', nick, region, f.uid)
        if channel:
            self.engine.set(f.uid, **channel)
        return {'cookie': f.cookie, 'who': f.uid, 'phone': f.setup}

    async def do_find(self, nick):
        return {'who': self.store.core.val('SELECT id FROM users WHERE nick=? ORDER BY id DESC', nick)}

    async def do_phone(self, who, kbps=5000, tracks=None, gone=False, nets=None, moves=0):
        """手機開始推流、改速度，或不見。nets：聚合的手機，每個網路各送多少。moves：連到一半換過幾次連接埠。"""
        code = self.store.core.val('SELECT code FROM channels WHERE user_id=?', who)
        mine = next((p for p in self.phones if p.path == f'live/{code}'), None)
        if gone:
            if mine:
                mine.vanish()
            return
        if not mine:
            name = self.store.core.val("SELECT name FROM keys WHERE user_id=? AND kind='publish' AND bundle='' AND revoked_at IS NULL ORDER BY id DESC", who)
            mine = Phone(self, SimpleNamespace(code=code, device=name))
        mine.kbps, mine.nets, mine.moves, mine.wait = kbps, nets, moves, 3000
        self.api.track[mine.path] = {t: (1920, 1080) if t.startswith('H') else None for t in tracks} if tracks else GOOD

    async def do_computer(self, who, sends):
        """電腦的網路壞了或好了。壞的時候，OBS 還說自己在串流，畫面卻送不回來。"""
        (self.cut.discard if sends else self.cut.add)(who)

    async def do_alone(self, who, on=True):
        """OBS 好好的，還在播，只是控制頁不見了：來源被刪掉，或電腦連不到 Cloudflare。"""
        (self.alone.add if on else self.alone.discard)(who)

    async def do_crowd(self, n):
        """一下子來了 n 個只註冊的人。0：讓他們都離開。"""
        with self.store.core.tx():
            self.store.core.run("DELETE FROM users WHERE login LIKE 'crowd%'")
            for i in range(n):
                self.store.core.run("INSERT INTO users(login,nick,state,created_at,seen_at) VALUES(?,'x','guest',?,?)", f'crowd{i}', int(time.time()), int(time.time()) + i)

    async def do_drops(self, who, times):
        """電腦剛剛斷線過幾次，每分鐘一次。"""
        live = self.engine.live(self.engine.channel(who))
        live.drops.extend(self.clock - 60 * n for n in range(times, 0, -1))

    async def do_agree(self):
        """使用者在 Twitch 的網頁上按了同意。"""
        self.twitch.agreed = True

    async def do_follow(self, name):
        """有人在 Twitch 按了追隨。剛連接好的話，等後端開始聽。"""
        for _ in range(200):
            if self.twitch.subs:
                break
            await asyncio.sleep(.1)
        for ws in self.twitch.sockets:
            if not ws.closed:
                await self.twitch.follow(ws, name, name)

    async def do_refuse(self, why, bonded=False):
        """手機連過來，但是 MediaMTX 不收。原因只寫在 log 裡。bonded：同時用兩個網路的手機。"""
        with open(self.conf.logs / 'mediamtx.log', 'a') as f:
            f.write(time.strftime('%Y/%m/%d %H:%M:%S', time.gmtime()) + f' INF [SRT] [conn {self.api.bond if bonded else "203.0.113.9"}:4242] closed: {why}\n')

    async def do_history(self, who):
        """補上最近 10 分鐘的數據，中間有一段訊號弱、一段斷線。"""
        live, t = self.engine.live(self.engine.channel(who)), int(time.time())
        live.points.clear()
        for i in range(120):
            weak, card = 40 <= i < 52, 80 <= i < 84
            kbps = 0 if card else 600 + i * 7 % 200 if weak else 4600 + i * 37 % 700
            live.points.append({'at': t - 600 + i * 5, 'kbps': kbps, 'low': int(kbps * .8), 'rtt': 48.0, 'loss': .4, 'lost': 2, 'mark': 'card' if card else 'weak' if weak else '', 'phone': not card})

    async def do_force(self, who, state=None):
        """Twitch 那邊的狀態。"""
        self.forced[who] = state

    async def do_walk(self, who):
        """在台北車站附近走 20 分鐘。走得夠遠，延遲 10 分鐘的地圖已經出了隱私區。"""
        t = int(time.time())
        place = self.extras.places.of(who)
        place.clear()
        for i in range(80):
            spot = {'_type': 'location', 'lat': HOME[0] + .012 + i * .0002, 'lon': HOME[1] + .012 + (i % 20) * .0002, 'acc': 5, 'tst': t - 1200 + i * 15}
            place.feed(spot)

    async def do_channel(self, who):
        ch = self.engine.channel(who)
        return {k: ch[k] for k in ('air', 'air_at', 'mode', 'tried', 'auto', 'away', 'hold', 'solo')}


if __name__ == '__main__':
    unittest.main(argv=['serve', 'Stage.test_serve'], verbosity=0)

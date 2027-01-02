"""規劃第 15.3 節的反向測試：能不能拿到、改到不該碰的東西。編號跟規劃一樣。"""
import asyncio
import json
import re
import time
import unittest

from support import KEY, PASSWORD, Browser, User, Phone, World
from relay.web import COOKIE

EVIL = '<img src=x onerror=alert(1)>'


class Outside(World):
    """沒有登入的人。"""

    async def test_1_everything_needs_a_login(self):
        seen = 0
        for route in self.site.app().router.routes():
            path = route.resource.canonical
            if path.startswith('/api/me') and route.method != 'HEAD':
                status, r = await Browser(self).call(route.method, path, {} if route.method == 'POST' else None)
                self.assertEqual((status, r), (401, {'error': 'login'}), path)
                seen += 1
        self.assertGreater(seen, 10)
        self.assertEqual((await Browser(self).ws())[1], 401)
        b = Browser(self)
        b.cookie = 'x' * 43
        self.assertEqual((await b.get('/api/me'))[0], 401)

    async def test_3_no_admin_addresses_here(self):
        f = await self.user()
        for path in '/api/state', '/api/invite', '/api/disable', '/api/pause', '/admin', '/api/reset2':
            for who in Browser(self), f:
                self.assertEqual((await who.get(path))[0], 404, path)
                self.assertIn((await who.post(path))[0], (404, 405), path)

    async def test_wrong_host(self):
        self.assertEqual((await Browser(self, origin='https://evil.test').get('/api/me'))[0], 421)
        self.assertEqual((await Browser(self, origin='https://evil.test').get('/healthz'))[0], 200)

    async def test_time(self):
        """測延遲的時鐘靠這個對時。沒有登入也能用。"""
        status, r = await Browser(self).get('/api/now')
        self.assertEqual((status, abs(r['now'] / 1000 - time.time()) < 5), (200, True))

    async def test_healthz(self):
        self.assertEqual(await Browser(self).get('/healthz'), (200, {'name': 'irl'}))
        self.api.up = False
        self.assertEqual((await Browser(self).get('/healthz'))[0], 503)

    async def test_headers(self):
        b = Browser(self)
        for path in '/api/me', '/healthz', '/nothing':
            await b.get(path)
            csp = b.headers['Content-Security-Policy']
            self.assertIn("default-src 'none'", csp)
            self.assertEqual('wss://live.irl.test' in csp, path != '/nothing')      # 打不開的頁面沒有程式，不用連任何地方
            self.assertNotIn('unsafe', csp)
            self.assertEqual(b.headers['Strict-Transport-Security'], 'max-age=31536000')
            self.assertEqual(b.headers['Referrer-Policy'], 'no-referrer')
            self.assertEqual(b.headers['X-Content-Type-Options'], 'nosniff')
            self.assertNotIn('Server', b.headers)


class Lost(World):
    """網頁打不開的時候：人看到的是說明，程式拿到的是代號。"""
    OPEN = 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8'      # 瀏覽器打開一頁時送的

    def told(self, b, page):
        """畫面上看得到的字。順便看標頭：不能存、不能載入任何東西。"""
        self.assertEqual((b.headers['Content-Type'], b.headers['X-Content-Type-Options']), ('text/html; charset=utf-8', 'nosniff'))
        self.assertIn('no-store', b.headers['Cache-Control'])
        self.assertNotRegex(b.headers['Content-Security-Policy'], 'script-src|unsafe')
        self.assertNotIn('Server', b.headers)
        return re.findall(r'>([^<>]+)<', re.sub(r'\s*\n\s*', '', page.split('<body>')[1]))

    async def test_people_see_words_not_codes(self):
        b = Browser(self)
        for path in '/nope', '/.env', '/admin/', '/s/x/a.css', '/api/nope', '/api/me', '/api/me/keys', '/tiles/a.pmtiles', '/live/' + 'a' * 20000:
            status, page = await b.get(path, Accept=self.OPEN)
            self.assertIn(status, (401, 404), path[:40])
            self.assertEqual(self.told(b, page), ['IRL 中繼站', '找不到這個頁面', '網址可能打錯了，或這個頁面已經移走了。', '回到首頁'], path[:40])
            self.assertIn('<title>找不到這個頁面 — IRL 中繼站</title>', page)
        self.assertEqual((await b.get('/nope', Accept=self.OPEN, Cookie='x=' + 'a' * 20000))[0], 404)      # 別的服務放了很大的 cookie
        status, page = await b.call('POST', '/nope', {}, Accept=self.OPEN)
        self.assertEqual((status, self.told(b, page)[1]), (405, '找不到這個頁面'))
        self.assertEqual((await Browser(self, origin='https://evil.test').get('/', Accept=self.OPEN))[0], 421)

    async def test_language(self):
        b = Browser(self)
        for says, lang, title in (None, 'zh-Hant-TW', '找不到這個頁面'), ('zh-TW,zh;q=0.9', 'zh-Hant-TW', '找不到這個頁面'), ('en-US,en', 'zh-Hant-TW', '找不到這個頁面'), \
                ('zh-CN,zh;q=0.9', 'zh-Hans', '找不到这个页面'), ('zh-Hans-CN', 'zh-Hans', '找不到这个页面'), ('zh-HK,zh-CN;q=0.8', 'zh-Hant-TW', '找不到這個頁面'):
            _, page = await b.get('/nope', Accept_Language=says)
            self.assertIn(f'<html lang="{lang}">', page, says)
            self.assertIn(title, self.told(b, page), says)

    async def test_programs_still_get_codes(self):
        b = Browser(self)
        self.assertEqual(await b.get('/api/nope'), (404, {'error': 'http'}))
        self.assertEqual((await b.get('/api/me'))[1]['error'], 'login')
        for path in '/tiles/', '/tiles/a.pmtiles':
            self.assertIn('error', (await b.get(path))[1], path)
        self.assertIn('error', (await b.post('/loc', {'Origin': None}, _type='location'))[1])      # 手機的定位 App

    async def test_our_own_mistakes(self):
        """程式出錯：畫面上不說是哪裡，log 只寫位置。"""
        b, self.files._by_path = Browser(self), None
        for says, title, acts in (None, '網站暫時出了問題', ['再試一次', '回到首頁']), ('zh-CN', '网站暂时出了问题', ['再试一次', '回到首页']):
            with self.assertLogs('web', 'ERROR') as logs:
                status, page = await b.get('/', Accept=self.OPEN, Accept_Language=says)
            told = self.told(b, page)
            self.assertEqual((status, told[1], told[3:]), (500, title, acts))
            self.assertNotRegex(page + ''.join(logs.output), 'NoneType|Traceback|AttributeError.*get')
        self.assertIn('<a class="btn main" href="">', page)                     # 空的網址：這一頁再載入一次
        with self.assertLogs('web', 'ERROR'):
            self.assertEqual(await b.get('/'), (500, {'error': 'server'}))


class Invites(World):
    async def test_5_only_once_and_only_in_time(self):
        link = (await self.admin('invite', nick='amy'))[1]['link']
        self.assertTrue(link.startswith('https://live.irl.test/i#'))
        code = link.split('#')[1]
        b = Browser(self)
        self.assertEqual((await b.post('/api/link', kind='invite', code=code))[1]['nick'], 'amy')
        self.assertEqual((await b.post('/api/accept', code=code, login='amy', password=PASSWORD))[1]['error'], 'agree')
        self.assertEqual((await b.post('/api/accept', code=code, login='amy', password='short', agree=True))[1]['error'], 'password')
        self.assertEqual((await b.post('/api/accept', code=code, login='a b', password=PASSWORD, agree=True))[1]['error'], 'login')
        self.assertEqual((await b.post('/api/accept', code=code, login='amy', password=PASSWORD, agree=True, lang='??'))[0], 200)      # 不認得的語言：當作繁體
        self.assertEqual((await Browser(self).post('/api/accept', code=code, login='eve', password=PASSWORD, agree=True))[1]['error'], 'link')
        code = (await self.admin('invite', nick='bob'))[1]['link'].split('#')[1]
        self.clock += 72 * 3600 + 1
        self.assertEqual((await b.post('/api/link', kind='invite', code=code))[0], 410)
        self.assertEqual((await b.post('/api/accept', code=code, login='bob', password=PASSWORD, agree=True))[0], 410)

    async def test_two_at_the_same_moment(self):
        code = (await self.admin('invite', nick='amy'))[1]['link'].split('#')[1]
        r = await asyncio.gather(*[Browser(self).post('/api/accept', code=code, login=f'amy{i}', password=PASSWORD, agree=True) for i in range(4)])
        self.assertEqual(sorted(s for s, _ in r), [200, 410, 410, 410])

    async def test_login_name_is_unique(self):
        await self.user('amy')
        code = (await self.admin('invite', nick='x'))[1]['link'].split('#')[1]
        self.assertEqual((await Browser(self).post('/api/accept', code=code, login='AMY', password=PASSWORD, agree=True))[1]['error'], 'taken')

    async def test_reset_link(self):
        f = await self.user()
        kind, link = (await self.admin('again', who=f.uid))[1].values()
        self.assertEqual(kind, 'reset')
        b, code = Browser(self), link.split('#')[1]
        self.assertEqual((await b.post('/api/reset', code=code, password='another long password'))[0], 200)
        self.assertEqual((await f.get('/api/me'))[0], 401)               # 舊的登入全部失效
        self.assertEqual((await b.post('/api/login', login='amy', password=PASSWORD))[0], 401)
        self.assertEqual((await b.post('/api/login', login='amy', password='another long password'))[0], 200)
        self.assertEqual((await b.post('/api/reset', code=code, password='third long password'))[0], 410)

    async def test_at_most_three(self):
        for n in 'amy', 'bob', 'cat':
            await self.admin('invite', nick=n)
        self.assertEqual((await self.admin('invite', nick='dan'))[1]['error'], 'full')


class TwoUsers(World):
    async def test_2_cannot_see_or_change_the_other(self):
        # 隨機的代碼是小寫字母和數字，偶爾會剛好拼出 bob。下面要找的字都帶著它拼不出來的字元，或是長到不可能碰巧
        a, b = await self.user('amy'), await self.user('bob-b', key='live_bobbobbobbob_XyZw')
        Phone(self, b)
        await self.seconds(8)
        self.assertEqual(self.channel(b)['air'], 'on')
        ws, hello = await a.ws()
        a.seen.append(('/ws', json.dumps(hello)))
        for path in '/api/me', '/api/me/state', '/api/me/keys':
            self.assertEqual((await a.get(path))[0], 200)
        await a.post('/api/me/live', do='stop')
        self.assertEqual((await a.post('/api/me/revoke', name=b.device))[0], 404)
        for k in 'uid', 'user_id', 'who', 'code':                        # 多塞一個欄位也沒有用
            await a.post('/api/me/live', do='stop', **{k: b.uid})
            self.assertEqual((await a.post('/api/me/settings', **{k: b.uid}))[1]['error'], 'value')
        await self.seconds(3)
        self.assertEqual(self.channel(b)['air'], 'on')
        self.assertEqual((await b.get('/api/me/keys'))[1]['keys'][0]['name'], b.device)
        text = '\n'.join(t for _, t in a.seen)
        for secret in b.code, 'bob-b', 'bobbobbobbob', b.device, b.secret, 'XyZw':
            self.assertNotIn(secret, text)

    async def test_websocket_only_gets_own_updates(self):
        a, b = await self.user('amy'), await self.user('bob')
        ws, hello = await a.ws()
        self.assertEqual(hello['t'], 'hello')
        Phone(self, b)
        await self.seconds(6)
        got = []
        with self.assertRaises(asyncio.TimeoutError):
            while True:
                got.append(await ws.receive_json(timeout=.3))
        self.assertTrue(got)
        self.assertTrue(all(m['t'] == 'state' and m['phone'] is None for m in got), got)

    async def test_6_origin_and_csrf(self):
        f = await self.user()
        for origin in 'https://evil.test', 'https://gps.irl.test', 'http://live.irl.test', 'null', None:
            status, r = await f.call('POST', '/api/me/live', {'do': 'stop'}, Origin=origin)
            self.assertEqual((status, r['error']), (403, 'origin'), origin)
            status, r = await f.call('POST', '/api/login', {'login': 'amy', 'password': PASSWORD}, Origin=origin)
            self.assertEqual((status, r['error']), (403, 'origin'), origin)
            if origin:
                self.assertEqual((await f.ws(origin=origin))[1], 403)
        for csrf in '', 'x' * 32, '一' * 32:
            status, r = await f.call('POST', '/api/me/live', {'do': 'stop'}, X_CSRF=csrf.encode().decode('latin-1'))
            self.assertEqual((status, r['error']), (403, 'csrf'))
        status, r = await f.call('POST', '/api/me/live', None, Content_Type='text/plain')
        self.assertEqual((status, r['error']), (415, 'json'))

    async def test_13_disable(self):
        f = await self.user()
        phone = Phone(self, f)
        await self.seconds(8)
        ws, _ = await f.ws()
        self.assertEqual((await self.admin('disable', who=f.uid))[0], 200)
        self.assertIn(phone.id, [c.id for c in self.api.kicked])
        self.assertNotIn(f.code, self.config())
        self.assertEqual((await f.get('/api/me'))[0], 401)
        self.assertEqual((await Browser(self).post('/api/login', login='amy', password=PASSWORD))[0], 401)
        while (m := await ws.receive(timeout=5)).type.name == 'TEXT':
            pass
        self.assertEqual(m.data, 4001)

    async def test_delete(self):
        f = await self.user()
        self.assertEqual((await self.admin('delete', who=f.uid))[0], 404)          # 要先停用
        await self.admin('disable', who=f.uid)
        self.assertEqual((await self.admin('delete', who=f.uid))[0], 200)
        self.assertFalse(list(self.conf.db.glob(f'user-{f.uid}.db*')))
        for table in 'users', 'channels', 'keys', 'targets', 'sessions', 'tickets', 'usage_daily':
            self.assertEqual(self.store.core.val(f'SELECT count(*) FROM {table}'), 0, table)
        self.assertNotIn('amy', str([tuple(r) for r in self.store.core.all('SELECT * FROM audit_log')]))
        g = await self.user('gil')
        self.assertNotEqual(g.uid, f.uid)                                # 編號不重複使用


class Passwords(World):
    async def test_12_guessing_gets_slow_but_others_can_log_in(self):
        await self.user('amy')
        await self.user('bob')
        b, codes = Browser(self), []
        for _ in range(10):
            codes.append((await b.post('/api/login', login='amy', password='wrong wrong wrong'))[0])
        self.assertEqual(codes, [401] * 5 + [429] * 5)
        status, r = await b.post('/api/login', login='amy', password=PASSWORD)
        self.assertEqual((status, r['error'], r['seconds'] <= 31), (429, 'wait', True))
        self.assertEqual((await b.post('/api/login', login='bob', password=PASSWORD))[0], 200)
        self.clock += 31
        self.assertEqual((await b.post('/api/login', login='amy', password=PASSWORD))[0], 200)       # 不會永久鎖住

    async def test_flood_does_not_pile_up(self):
        r = await asyncio.gather(*[Browser(self).post('/api/login', login=f'nobody{i}', password='x' * 20) for i in range(60)])
        self.assertEqual({s for s, _ in r}, {401, 429})
        self.assertGreater(sum(s == 429 for s, _ in r), 20)
        self.clock += 120
        await self.user('amy')
        self.assertEqual((await Browser(self).post('/api/login', login='amy', password=PASSWORD))[0], 200)

    async def test_wait_is_never_longer_than_five_minutes(self):
        await self.user('amy')
        for _ in range(30):
            self.accounts.throttle.failed('amy')
        self.assertLessEqual((await Browser(self).post('/api/login', login='amy', password=PASSWORD))[1]['seconds'], 301)

    async def test_unknown_account_looks_the_same(self):
        await self.user('amy')
        a = await Browser(self).post('/api/login', login='amy', password='wrong wrong wrong')
        b = await Browser(self).post('/api/login', login='nobody', password='wrong wrong wrong')
        self.assertEqual(a, b)

    async def test_ask_again_after_fifteen_minutes(self):
        f = await self.user()
        self.clock += 15 * 60 + 1
        for path, data in ('device', {'label': 'x'}), ('target', {'key': KEY}), ('password', {'password': 'a new long password'}):
            self.assertEqual((await f.post(f'/api/me/{path}', **data))[1]['error'], 'again', path)
        self.assertEqual((await f.post('/api/me/live', do='stop'))[0], 200)        # 直播的動作不用
        self.assertEqual((await f.post('/api/me/again', password='nope nope nope'))[0], 401)
        self.assertEqual((await f.post('/api/me/again', password=PASSWORD))[0], 200)
        self.assertEqual((await f.post('/api/me/device', label='x'))[0], 200)

    async def test_new_password_signs_out_the_others(self):
        f, other = await self.user(), User(self)
        await other.post('/api/login', login='amy', password=PASSWORD)
        await other.me()
        self.assertEqual((await f.post('/api/me/password', password='a new long password'))[0], 200)
        self.assertEqual((await f.get('/api/me'))[0], 200)
        self.assertEqual((await other.get('/api/me'))[0], 401)

    async def test_new_password_ends_the_reset_link(self):
        """自己改好密碼之後，之前要的重設連結不能再用。拿到那個連結的人，不能把密碼改掉。"""
        f = await self.user()
        code = (await self.admin('again', who=f.uid))[1]['link'].split('#')[1]
        self.assertEqual((await f.post('/api/me/password', password='a new long password'))[0], 200)
        self.assertEqual((await Browser(self).post('/api/reset', code=code, password='another long password'))[0], 410)
        self.assertEqual((await Browser(self).post('/api/login', login='amy', password='a new long password'))[0], 200)
        self.assertEqual((await Browser(self).post('/api/phone', code=f.setup['web'].split('#')[1]))[0], 200)       # 還沒匯入的手機不受影響

    async def test_page_that_does_not_read_is_still_closed(self):
        f = await self.user()
        q = self.engine.listen(f.uid)             # 一直不收資料的網頁
        for i in range(80):
            self.engine.send(f.uid, {'t': i})
        self.engine.close(f.uid)
        for i in range(80):
            self.engine.send(f.uid, {'t': i})
        self.assertEqual((q.qsize(), q.get_nowait()), (1, None))

    async def test_session_lasts_thirty_days_and_slides(self):
        f = await self.user()
        for _ in range(3):
            self.clock += 29 * 86400
            self.assertEqual((await f.get('/api/me'))[0], 200)
        self.clock += 31 * 86400
        self.assertEqual((await f.get('/api/me'))[0], 401)

    async def test_cookie(self):
        await self.user('amy')
        r = await self.http.post(f'http://127.0.0.1:{self.port}/api/login', json={'login': 'amy', 'password': PASSWORD},
                                 headers={'Host': 'live.irl.test', 'Origin': 'https://live.irl.test'})
        c = r.headers['Set-Cookie']
        self.assertTrue(c.startswith(COOKIE + '='))
        for part in 'Secure', 'HttpOnly', 'SameSite=Lax', 'Path=/':
            self.assertIn(part, c)
        self.assertNotIn('Domain', c)
        self.assertEqual(r.headers['Cache-Control'], 'no-store')


class Codes(World):
    async def test_4_phone_login_code(self):
        f = await self.user()
        home = f.setup['web']
        self.assertTrue(home.startswith('https://live.irl.test/m#'))
        b, code = Browser(self), home.split('#')[1]
        self.assertEqual((await b.post('/api/phone', code=code))[0], 200)
        self.assertEqual((await b.me())['scope'], 'phone')
        self.assertEqual((await b.post('/api/me/live', do='stop'))[0], 200)        # 可以操作直播
        self.assertEqual((await b.get('/api/me/keys'))[1]['error'], 'scope')       # 看不到碼，也改不了設定
        for path, data in ('device', {}), ('target', {'key': KEY}), ('settings', {'auto': False}), ('revoke', {'name': f.device}), \
                ('password', {'password': 'a new long password'}), ('again', {'password': PASSWORD}):
            self.assertEqual((await b.post(f'/api/me/{path}', **data))[1]['error'], 'scope', path)
        self.assertEqual((await Browser(self).post('/api/phone', code=code))[0], 410)        # 只能用一次

    async def test_4_codes_do_only_one_thing(self):
        f = await self.user()
        phone = f.setup['web'].split('#')[1]
        for kind in 'invite', 'reset':
            self.assertEqual((await Browser(self).post('/api/link', kind=kind, code=phone))[0], 410)
        self.assertEqual((await Browser(self).post('/api/reset', code=phone, password=PASSWORD))[0], 410)
        for kind in 'read', 'agent', 'overlay', 'loc':                   # 推流碼不能當別的碼用
            with self.assertRaises(Exception):
                self.accounts.by_key(kind, f.secret)
        self.assertEqual(self.accounts.by_key('publish', f.secret)['uid'], f.uid)

    async def test_lost_phone(self):
        f = await self.user()
        code = f.setup['web'].split('#')[1]
        b = Browser(self)
        self.assertEqual((await b.post('/api/phone', code=code))[0], 200)
        Phone(self, f)
        await self.seconds(3)
        self.assertEqual((await f.post('/api/me/revoke', name=f.device))[0], 200)
        self.assertTrue(self.api.kicked)
        self.assertEqual((await b.get('/api/me'))[0], 401)               # 那支手機的瀏覽器也登出
        self.assertEqual((await f.get('/api/me'))[0], 200)
        self.assertEqual((await f.get('/api/me/keys'))[1]['keys'], [])
        self.assertEqual((await f.post('/api/me/revoke', name=f.device))[0], 404)

    async def test_setup_for_the_phone(self):
        """匯入的連結是網頁做的（site/apps.js），這裡只給每一格要填什麼。"""
        f = await self.user()
        s, phrase = f.setup['srt'], f.setup['srt']['passphrase']
        self.assertEqual(set(f.setup), {'name', 'srt', 'bond', 'web', 'backup'})
        self.assertEqual(s, {'url': f'srt://{f.code}.in.irl.test:8891', 'streamid': f'publish:live/{f.code}:{f.device}:{f.secret}', 'passphrase': phrase, 'latency': 3000})
        self.assertTrue(len(phrase) == 40 and phrase.isalnum() and len(f.secret) == 32 and f.secret.isalnum())
        self.assertEqual(f.setup['bond'], f'srtla://{f.code}.in.irl.test:8892')            # 同時用兩個網路：同一把碼，只有連到哪裡不一樣
        self.assertIsNone(f.setup['backup'])                             # 備援線路還沒開

    async def test_whole_channel_reset(self):
        f = await self.user()
        before = f.setup['srt']['passphrase']
        self.assertIn(before, self.config())
        self.assertEqual((await self.admin('reset', who=f.uid))[0], 200)
        self.assertNotIn(before, self.config())
        self.assertEqual((await f.get('/api/me/keys'))[1]['keys'], [])
        self.assertNotEqual((await f.post('/api/me/device'))[1]['srt']['passphrase'], before)

    async def test_at_most_five_phones(self):
        f = await self.user()
        for _ in range(4):
            self.assertEqual((await f.post('/api/me/device'))[0], 200)
        self.assertEqual((await f.post('/api/me/device'))[1]['error'], 'toomany')


class Input(World):
    async def test_10_text_is_kept_as_text(self):
        status, r = await self.admin('invite', nick=EVIL)
        self.assertEqual(status, 400)                                    # 太長
        link = (await self.admin('invite', nick='<b>x</b>'))[1]['link']
        b = Browser(self)
        self.assertEqual((await b.post('/api/link', kind='invite', code=link.split('#')[1]))[1]['nick'], '<b>x</b>')
        self.assertTrue(b.headers['Content-Type'].startswith('application/json'))
        f = await self.user('amy')
        self.assertEqual((await f.post('/api/me/device', label=EVIL))[0], 200)
        self.assertEqual((await f.get('/api/me/keys'))[1]['keys'][-1]['label'], EVIL)

    async def test_twitch_key_shape(self):
        f = await self.user(key=None)
        for bad in '', 'live_', 'hello', 'live_abc?x=1', 'live_1234567890"\n  x: 1', 'https://evil.test/app#live_12345678901', ['x'], 5, True:
            self.assertEqual((await f.post('/api/me/target', key=bad))[1]['error'], 'twitchkey', bad)
        self.assertEqual((await f.post('/api/me/target', key=f'  {KEY}\n'))[1], {'target': KEY[-4:]})
        self.assertEqual((await f.me())['target'], KEY[-4:])
        self.assertEqual((await f.post('/api/me/target', key=None))[0], 200)
        self.assertIsNone((await f.me())['target'])

    async def test_new_key_needs_a_new_trial(self):
        f = await self.user()
        self.assertTrue((await f.me())['tried'])
        await f.post('/api/me/target', key='live_another_key_12345')
        self.assertFalse((await f.me())['tried'])

    async def test_settings(self):
        f = await self.user()
        for bad in {'auto': 1}, {'auto': 'no'}, {'offair': 7}, {'offair': True}, {'card': 'x'}, {'mode': 'x'}, {'lang': 'en'}, {'china': 1}, {'china': 'yes'}, {'tried': True}, {'quota': 9}:
            self.assertEqual((await f.post('/api/me/settings', **bad))[1]['error'], 'value', bad)
        self.assertEqual((await f.post('/api/me/settings', auto=False, offair=30, lang='cn', china=True))[0], 200)
        me = await f.me()
        self.assertEqual((me['auto'], me['offair'], me['settings']), (False, 30, {'lang': 'cn', 'china': True, 'twitch': '', 'orders': False}))

    async def test_strange_bodies(self):
        f = await self.user()
        for body in b'', b'[]', b'{', b'"x"', b'null', b'\xff\xfe':
            async with self.http.post(f'http://127.0.0.1:{self.port}/api/me/live', data=body, headers={
                    'Host': 'live.irl.test', 'Origin': 'https://live.irl.test', 'Cookie': f'{COOKIE}={f.cookie}', 'X-CSRF': f.csrf, 'Content-Type': 'application/json'}) as r:
                self.assertEqual((r.status, (await r.json())['error']), (400, 'json'), body)
        self.assertEqual((await f.post('/api/me/live', do='__init__'))[1]['error'], 'what')
        self.assertEqual((await f.post('/api/me/live', x='y' * 100000))[0], 413)


class Secrets(World):
    async def test_11_nothing_leaks(self):
        f = await self.user()
        known = {'推流碼': f.secret, '平台金鑰': KEY, 'passphrase': f.setup['srt']['passphrase'], '密碼': PASSWORD, '登入狀態': f.cookie,
                 '讀取 passphrase': self.vault.open(self.channel(f)['read_pass'], f'{f.uid}:read')}
        f.seen.clear()
        Phone(self, f)
        await self.seconds(10)
        for path in '/api/me', '/api/me/state', '/api/me/keys':
            await f.get(path)
        for do in 'away', 'back', 'stop', 'nonsense':
            await f.post('/api/me/live', do=do)
        ws, hello = await f.ws()
        admin = Browser(self, port=self.ctl_port)
        await admin.get('/api/state')
        said = json.dumps(hello) + '\n'.join(t for _, t in f.seen + admin.seen) + '\n'.join(self.logged)
        self.store.core.run('PRAGMA wal_checkpoint(TRUNCATE)')
        disk = b''.join(p.read_bytes() for p in self.conf.db.iterdir())
        for name, value in known.items():
            self.assertNotIn(value, said, f'{name} 出現在 API 回應或 log')
            self.assertNotIn(value.encode(), disk, f'{name} 出現在資料庫檔')

    async def test_secrets_cannot_move_to_another_user(self):
        a, b = await self.user('amy'), await self.user('bob')
        sealed = self.store.core.val('SELECT secret FROM targets WHERE user_id=?', a.uid)
        with self.assertRaises(ValueError):
            self.vault.open(sealed, f'{b.uid}:twitch')


class Pages(World):
    def test_notes_stay_home(self):
        """註解不送出去，但是程式、行號、別人的授權聲明都不變。"""
        from relay.web import Files
        root = self.root / 'notes'
        (root / 'map').mkdir(parents=True)
        js = "// 進入點\n/** 說明。 */ const a = 1;\n  /**\n   * 好幾行\n   */\nconst b = 'https://x/y';  // 行尾的留著\n/** 一行 */\nexport { a, b };\n"
        for name, text in ('a.js', js), ('a.css', '/* 顏色 */\na{color:red}      /* 紅\n的 */\n'), ('map/lib.js', '// @license BSD\nlet c;\n'), ('i.html', '<!-- x -->'):
            (root / name).write_text(text, encoding='utf-8')
        got = Files({}, root)
        sent = {path.split('/', 3)[3]: entry[0].decode() for path, entry in got._by_path.items()}
        self.assertEqual(sent['a.js'], "\n/** 說明。 */ const a = 1;\n\n\n\nconst b = 'https://x/y';  // 行尾的留著\n\nexport { a, b };\n")
        self.assertEqual((sent['a.css'], sent['map/lib.js'], sent['i.html']), ('\na{color:red}      \n\n', '// @license BSD\nlet c;\n', '<!-- x -->'))

    async def test_static_files(self):
        root = self.root / 'site'
        root.mkdir()
        (root / 'index.html').write_text('<!doctype html><script type="module" src="/s/app.js"></script>' + 'hello ' * 100)
        for name in 'app.js', 'sw.js':
            (root / name).write_text('1')
        (root / 'index.html').write_text((root / 'index.html').read_text() + '<meta property="og:image" content="https://live.example.com/share.png">')
        (root / 'share.png').write_bytes(b'PNG "/s/ //live.example.com/')
        from relay.web import PAGES, Files
        first = Files(PAGES, root, host='live.irl.test')
        self.files._by_path.update(first._by_path)
        b, base = Browser(self), f'/s/{first.build}/'
        for path in '/', '/i', '/r', '/m':
            self.assertEqual((await b.get(path))[0], 200)
            self.assertEqual(b.headers['Content-Type'], 'text/html; charset=utf-8')
        self.assertEqual((await b.get('/', Accept_Encoding='gzip'))[0], 200)
        self.assertEqual(b.headers['Content-Encoding'], 'gzip')
        self.assertIn('no-transform', b.headers['Cache-Control'])
        for tag in b.headers['ETag'], 'W/' + b.headers['ETag']:               # Cloudflare 會改成後面那種
            self.assertEqual((await b.get('/', If_None_Match=tag))[0], 304)
        self.assertIn(f'src="{base}app.js"', (await b.get('/'))[1])
        self.assertIn('content="https://live.irl.test/share.png"', (await b.get('/'))[1])       # 聊天軟體只認完整的網址
        self.assertEqual(first._by_path['/share.png'][0], (root / 'share.png').read_bytes())     # 圖不能動到
        self.assertEqual(((await b.get('/share.png'))[0], b.headers['Content-Type']), (200, 'image/png'))
        for path, keep in ('/', 'no-cache'), ('/sw.js', 'no-cache'), (base + 'app.js', 'immutable'):
            self.assertEqual((await b.get(path))[0], 200)
            self.assertIn(keep, b.headers['Cache-Control'])
            self.assertIn('html' if path == '/' else 'javascript', b.headers['Content-Type'])
        for path in '/s/../relay/web.py', '/s/%2e%2e/relay/web.py', base + '../relay/web.py', '/s/', base, base + 'nope', '/s/app.css', '/index.html', '/.env':
            self.assertEqual((await b.get(path))[0], 404, path)
            self.assertIn('no-store', b.headers['Cache-Control'], path)        # 不然 Cloudflare 會有幾分鐘都說沒有
        for path in '/s/app.js', '/s/000000000000/app.js':                    # 更新之前就打開的頁面會要這種
            status, text = await b.get(path)
            self.assertEqual((status, b.headers['Cache-Control'], 'location.reload()' in text), (200, 'no-store', True), path)
        # 內容一變，每一個檔案的網址都換掉：瀏覽器裡就算存著舊的，也不會跟新的混在一起
        (root / 'app.js').write_text('2')
        again = Files(PAGES, root)
        self.assertNotEqual(again.build, first.build)
        self.assertEqual(set(again._by_path) & set(first._by_path), set(PAGES) - {'/o', '/agent', '/clock'})
        self.assertEqual(Files(PAGES, root).build, again.build)

    async def test_pages_learn_about_updates(self):
        """頁面靠這個知道中繼站更新過了，自己換成新的（dom.js 的 renew）。"""
        f = await self.user()
        _, hello = await f.ws()
        setup = (await f.post('/api/me/obs', label='電腦'))[1]
        agent, picture = [await self.door(path, setup[k].split('#')[1]) for path, k in (('/ws/agent', 'agent'), ('/ws/o', 'overlay'))]
        asked = (await f.post('/api/o', code=setup['overlay'].split('#')[1]))[1]
        admin = (await Browser(self, port=self.ctl_port).get('/api/state'))[1]
        said = [hello, (await f.get('/api/me/state'))[1], await agent.receive_json(timeout=5), await picture.receive_json(timeout=5), asked, admin]
        self.assertEqual([m['build'] for m in said], [self.files.build] * 6)


if __name__ == '__main__':
    unittest.main()

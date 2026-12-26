"""登入頁的 Cloudflare 驗證。Cloudflare 是假的：照它的文件回答，也會故意答錯、答不出來。"""
import asyncio
import unittest

from aiohttp import web

from support import PASSWORD, Browser, World
from relay import turnstile
from relay.turnstile import Turnstile
from relay.web import Site

SITE_KEY, SECRET = '0x4AAAAAAAsitekey1234567', '0x4AAAAAAAsecret123456789012345678'
GOOD = {'success': True, 'action': 'login', 'hostname': 'live.irl.test', 'error-codes': []}


class Checked(World):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.replies, self.asked, self.hold = {'good': GOOD}, [], None
        app = web.Application()
        app.router.add_post('/siteverify', self.siteverify)
        (self.root / 'turnstile.key').write_text(SECRET + '\n')
        for k, v in {'turnstile': SITE_KEY, 'turnstile_key': self.root / 'turnstile.key', 'turnstile_url': f'http://127.0.0.1:{await self._listen(app)}/siteverify'}.items():
            object.__setattr__(self.conf, k, v)
        self.site = Site(self.conf, self.store, self.vault, self.accounts, self.engine, self.extras, self.proxies, self.files)
        self.site.turnstile._clock = lambda: self.clock
        self.port = await self._listen(self.site.app())

    async def siteverify(self, request):
        d = await request.post()
        self.asked.append(dict(d))
        if self.hold:
            await self.hold.wait()
        if d['secret'] != SECRET:
            return web.json_response({'success': False, 'error-codes': ['invalid-input-secret']})
        r = self.replies.get(d['response'], {'success': False, 'error-codes': ['invalid-input-response']})
        return r if isinstance(r, web.Response) else web.json_response(r)

    async def login(self, *token, password=PASSWORD, who='amy', browser=None):
        status, r = await (browser or Browser(self)).post('/api/login', login=who, password=password, **({'human': token[0]} if token else {}))
        return r.get('error', status)

    def audit(self):
        return self.store.core.val("SELECT action FROM audit_log WHERE action LIKE 'login%' ORDER BY id DESC")

    async def test_a_person(self):
        await self.user()
        self.assertEqual(await self.login('good'), 200)
        self.assertEqual((self.asked, self.audit()), ([{'secret': SECRET, 'response': 'good'}], 'login'))         # 沒有送 IP
        for _ in range(30):                                              # 有通過的，次數沒有限制
            self.assertEqual(await self.login('good'), 200)
        self.assertEqual(await self.login('good', password='not the password'), 'wrong')

    async def test_the_login_page_is_told(self):
        self.assertEqual(await Browser(self).get('/api/me'), (401, {'error': 'login', 'human': SITE_KEY}))
        self.conf.turnstile_key.unlink()                                 # 少了 Secret Key 就沒辦法檢查：不顯示，也不擋
        self.assertEqual(await Browser(self).get('/api/me'), (401, {'error': 'login'}))
        await self.user()
        for _ in range(25):
            self.assertEqual(await self.login(), 200)
        self.assertEqual((self.asked, self.audit()), ([], 'login'))

    async def test_whoever_does_not_pass_gets_only_a_few_tries(self):
        await self.user()
        self.replies.update({
            'spent': {'success': False, 'error-codes': ['timeout-or-duplicate']}, 'silent': {'success': False}, 'odd': {'success': 'true', 'action': 'login', 'hostname': 'live.irl.test'},
            'elsewhere': {**GOOD, 'hostname': 'evil.test'}, 'other page': {**GOOD, 'action': 'signup'}, 'bare': {'success': True}, 'list': [1], 'html': web.Response(status=502, text='<html>')})
        bad = [*self.replies][1:]
        for token in bad:
            self.assertEqual((await self.login(token), self.audit()), (200, 'login-unchecked'), token)            # 還是進得去：開著 VPN 的人常常這樣
        n = len(self.asked)
        for token in None, '', 5, ['good'], 'x' * 2049:
            self.assertEqual((await self.login(token), self.audit()), (200, 'login-unchecked'), str(token)[:20])
        self.assertEqual((n, len(self.asked)), (len(bad), n))            # 一看就不是權杖的，不用去問
        for i in range(Turnstile.SPARE - len(bad) - 5):
            self.assertEqual(await self.login(password='guess' if i < 2 else PASSWORD), 'wrong' if i < 2 else 200)         # 猜錯的也算
        self.assertEqual([await self.login(), await self.login('spent'), await self.login(who='bob')], ['human'] * 3)     # 全部的人加起來算
        self.assertEqual(await self.login('good'), 200)                  # 通過的人不受影響
        self.clock += 3601
        self.assertEqual(await self.login(), 200)
        text = '\n'.join(self.logged)
        self.assertIn('timeout-or-duplicate', text)
        self.assertEqual(sum('Cloudflare' in x for x in self.logged), Turnstile.SPARE + 1)                         # 擋下來的不寫，不然紀錄會被洗掉
        for secret in SECRET, PASSWORD, 'elsewhere':
            self.assertNotIn(secret, text)

    async def test_cloudflare_is_down(self):
        await self.user()
        object.__setattr__(self.conf, 'turnstile_url', 'http://127.0.0.1:9/siteverify')
        self.assertEqual((await self.login('good'), self.audit()), (200, 'login-unchecked'))

    async def test_a_crowd(self):
        await self.user()
        self.hold = asyncio.Event()
        crowd = [asyncio.ensure_future(self.login('good')) for _ in range(Turnstile.BUSY)]
        await self.until(lambda: len(self.asked) == Turnstile.BUSY)
        self.assertEqual((await self.login('good'), len(self.asked)), (200, Turnstile.BUSY))                       # 不再多問，算沒有通過
        self.assertEqual(self.audit(), 'login-unchecked')
        self.hold.set()
        self.assertEqual(await asyncio.gather(*crowd), [200] * Turnstile.BUSY)
        self.assertEqual(await self.login('good'), 200)

    async def test_a_phone_that_is_already_in(self):
        amy, bob = await self.user('amy'), await self.user('bob')
        phone = Browser(self)
        self.assertEqual((await phone.post('/api/phone', code=amy.setup['web'].split('#')[1]))[0], 200)
        self.assertEqual((await self.login(who='Amy', browser=phone), self.audit()), (200, 'login'))              # 自己的帳號：不用再驗證
        self.assertEqual((await self.login(who='bob', browser=phone), self.audit()), (200, 'login-unchecked'))    # 拿自己的登入去試別人的：照樣要
        self.assertEqual((bob.uid != amy.uid, self.asked), (True, []))

    async def test_headers(self):
        b = Browser(self)
        for path, there in ('/', True), ('/api/me', True), ('/o', False), ('/agent', False):
            await b.get(path)
            csp = dict(x.strip().split(' ', 1) for x in b.headers['Content-Security-Policy'].split(';'))
            self.assertEqual((csp['script-src'], csp.get('frame-src')), (("'self' https://challenges.cloudflare.com", 'https://challenges.cloudflare.com') if there else ("'self'", None)), path)

    async def test_which_secret_key_works(self):
        self.assertEqual(await turnstile.trouble(self.conf, SECRET), '')
        self.assertIn('不認得', await turnstile.trouble(self.conf, SITE_KEY))
        self.replies[turnstile.PROBE] = {'success': True}                # Cloudflare 給測試用的那一把：什麼都說通過
        self.assertEqual(await turnstile.trouble(self.conf, SECRET), '')
        object.__setattr__(self.conf, 'turnstile_url', 'http://127.0.0.1:9/siteverify')
        said = await turnstile.trouble(self.conf, SECRET)
        self.assertIn('問不到', said)
        self.assertNotIn(SECRET, said)


if __name__ == '__main__':
    unittest.main()

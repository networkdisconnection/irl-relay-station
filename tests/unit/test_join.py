"""自己註冊、忘記密碼、申請直播、管理頁的審核。Cloudflare 的驗證是假的，照 test_turnstile.py 的樣子；信寄到替身（post.py）。"""
import asyncio
import json
import sqlite3
import unittest

from aiohttp import web

from support import KEY, PASSWORD, Browser, User, World, mock
from relay import accounts, keeper, store
from relay.accounts import PACE
from relay.admin import GUESTS, SLOTS
from relay.mail import Codes
from relay.store import Store
from relay.web import Site

SITE_KEY, SECRET = '0x4AAAAAAAsitekey1234567', '0x4AAAAAAAsecret123456789012345678'
ASK = {'twitch': 'amy_tw', 'about': '週末騎車，\n用手機直播', 'contact': 'Discord：amy#1234', 'agree': True}
OTHER = 'another long password'
MAY = {'GET /api/me', 'GET /api/me/features', 'POST /api/me/logout', 'POST /api/me/again', 'POST /api/me/password', 'POST /api/me/email/code', 'POST /api/me/email',
       'POST /api/me/ask', 'POST /api/me/leave'}                         # 只註冊的人能用的，就這幾個


class Open(World):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.mailing()
        self.asked = []
        app = web.Application()
        app.router.add_post('/siteverify', self.siteverify)
        (self.root / 'turnstile.key').write_text(SECRET)
        for k, v in {'turnstile': SITE_KEY, 'turnstile_key': self.root / 'turnstile.key', 'turnstile_url': f'http://127.0.0.1:{await self._listen(app)}/siteverify'}.items():
            object.__setattr__(self.conf, k, v)
        self.site = Site(self.conf, self.store, self.vault, self.accounts, self.engine, self.extras, self.proxies, self.files)
        self.port = await self._listen(self.site.app())
        self.assertEqual((await self.admin('join', on=True))[0], 200)

    async def siteverify(self, request):
        token = (await request.post())['response']
        self.asked.append(token)
        return web.json_response({'success': token != 'bad', 'action': token.removeprefix('from ') if token.startswith('from ') else 'join', 'hostname': 'live.irl.test'})

    async def code(self, email, human='good', where='join', **h):
        """第一步：請它寄驗證碼。回傳錯誤的代號，寄出去了就是空的。"""
        status, r = await Browser(self).post(f'/api/{where}/code', h, email=email, **({'human': human} if human else {}))
        await self.delivered()
        return r.get('error', '')

    async def join(self, name='amy', password=PASSWORD, human='good', browser=None, email=None, code=None, **h):
        b, email = browser or User(self), email or f'{name.lower()}@example.com'
        if wrong := code is None and await self.code(email, human, **h):
            return wrong
        status, r = await b.post('/api/join', h, email=email, code=code or self.post.code(email), login=name, password=password)
        if status == 200:
            self.assertTrue((await b.me())['guest'])
            b.uid = self.store.core.val('SELECT id FROM users WHERE login=?', name)
            return b
        return r['error']

    async def state(self):
        return (await Browser(self, port=self.ctl_port).get('/api/state'))[1]

    async def approved(self, name='amy', **how):
        f = await self.join(name)
        self.assertEqual((await f.post('/api/me/ask', **ASK))[0], 200)
        self.assertEqual(await self.admin('approve', who=f.uid, **how), (200, {'ok': True}))
        return f


class Joining(Open):
    async def test_only_while_it_is_open(self):
        out, door = Browser(self), {'error': 'login', 'human': SITE_KEY, 'mail': True, 'contact': 'support@irl.test'}
        self.assertEqual(await out.get('/api/me'), (401, {**door, 'open': True}))
        await self.admin('join', on=False, contact='  Discord：owner  ')
        self.assertEqual(await out.get('/api/me'), (401, {**door, 'contact': 'Discord：owner'}))
        self.assertEqual((await self.join(), await self.join(code='123456'), self.asked, self.post.letters), ('closed', 'closed', [], []))
        await self.admin('join', on=True, contact='')
        self.assertEqual(await out.get('/api/me'), (401, {**door, 'open': True}))
        for key, lack, left in (self.conf.mail_key, 'nomail', {'human': SITE_KEY}), (self.conf.turnstile_key, 'nohuman', {}):      # 少了一樣：登入照常，但不能註冊，也不能再打開
            key.unlink()
            self.assertEqual(await out.get('/api/me'), (401, {'error': 'login', 'contact': 'support@irl.test', **left}))
            self.assertEqual((await self.join(), await self.join(code='123456')), ('closed', 'closed'))
            self.assertEqual(((await self.admin('join', on=True))[1]['error'], (await self.state())['join']['lack']), (lack, lack))
        self.assertEqual((await self.admin('join', on=False))[0], 200)

    async def test_a_new_install_is_closed(self):
        new = self.root / 'new'
        new.mkdir()
        s = Store(new)
        self.addCleanup(s.close)
        self.assertIsNone(s.get('join'))

    async def test_only_people(self):
        for token in None, 'bad', 'from login', 'from forgot', 5:        # 別的頁面拿到的權杖，不能拿來註冊
            self.assertEqual(await self.join(human=token), 'robot', token)
        object.__setattr__(self.conf, 'turnstile_url', 'http://127.0.0.1:9/siteverify')
        self.assertEqual(await self.join(), 'robot')                     # 問不到 Cloudflare 也不行，跟登入不一樣
        self.assertEqual((self.store.core.val('SELECT count(*) FROM users'), self.post.letters), (0, []))

    async def test_only_with_the_code_from_the_letter(self):
        amy = 'amy@example.com'
        for bad in '', 'amy', 'amy@example', 'amy@example.com\nBcc: bob@example.com', None, ['amy@example.com']:
            self.assertEqual(await self.code(bad), 'email', bad)
        self.assertEqual(self.asked, [])                                 # 權杖只能用一次，這些不用去問
        self.assertEqual(await self.code(' AMY@Example.com '), '')
        code, m = self.post.code(amy), self.post.letters[-1]
        self.assertEqual((m['To'], m['Subject']), (amy, f'IRL 中繼站：驗證碼 {code}'))
        self.assertEqual(self.store.core.val('SELECT count(*) FROM users'), 0)             # 還沒有建立任何東西
        other = f'{(int(code) + 1) % 10 ** 6:06}'
        for email, given in (amy, other), (amy, ''), ('bob@example.com', code):
            self.assertEqual(await self.join(email=email, code=given or 'x'), 'code')
        f = await self.join(email=amy, code=code)
        self.assertEqual((await f.me())['email'], amy)
        self.assertEqual(await self.join('bob', email=amy, code=code), 'code')             # 只能用一次

    async def test_the_same_address_again(self):
        """已經有帳號的 Email：網頁上看不出來，只有收到信的人知道。"""
        await self.join('amy')
        self.clock += 61
        self.assertEqual(await self.code('Amy@example.com'), '')         # 跟沒有帳號的一樣
        m = self.post.to('amy@example.com')[-1]
        text = m.get_body(('plain',)).get_content()
        self.assertEqual(m['Subject'], 'IRL 中繼站：你已經有帳號了')
        self.assertIn('\namy\n', text)
        self.assertIn('https://live.irl.test/forgot', text)
        [real] = [c[0] for k, c in self.accounts.codes._codes.items() if k == ('join', 'amy@example.com')]
        self.assertNotIn(real, text)
        self.assertEqual(await self.join('eve', email='amy@example.com', code=real), 'code')                      # 就算猜中也沒有用

    async def test_name_and_password(self):
        await self.user('bob')
        self.assertEqual(await self.code('cat@example.com'), '')
        code = self.post.code('cat@example.com')
        for name, password, error in ('a b', PASSWORD, 'login'), ('', PASSWORD, 'login'), ('cat@example.com', PASSWORD, 'login'), ('cat', 'short', 'password'), ('catcatcatcat', 'CatCatCatCat', 'password'), ('BOB', PASSWORD, 'taken'):
            self.assertEqual(await self.join(name, password, email='cat@example.com', code=code), error)
        self.assertIsInstance(await self.join('cat', email='cat@example.com', code=code), Browser)                # 改好之後，同一組驗證碼還能用
        self.assertEqual(await self.join('BOB', code='123456'), 'code')  # 沒有驗證碼的人，不能拿這裡查哪些帳號有人用
        for name in 'dog', 'eel':
            self.assertEqual(await self.code(f'{name}@example.com'), '')
        both = await asyncio.gather(self.join('Fox', email='dog@example.com', code=self.post.code('dog@example.com')), self.join('fox', email='eel@example.com', code=self.post.code('eel@example.com')))
        self.assertEqual(sorted(str(x) if isinstance(x, str) else '' for x in both), ['', 'taken'])

    async def test_one_code_used_twice_at_once(self):
        self.assertEqual(await self.code('amy@example.com'), '')
        code = self.post.code('amy@example.com')
        both = await asyncio.gather(*[self.join(n, email='amy@example.com', code=code) for n in ('amy', 'bob')])
        self.assertEqual(sorted(str(x) if isinstance(x, str) else '' for x in both), ['', 'code'])

    async def test_not_too_many_letters(self):
        self.proxies.tunnel = {'127.0.0.1'}
        where = lambda n: {'CF_Connecting_IP': f'203.0.{n}.7', 'CF_IPCountry': 'TW'}  # noqa: E731
        self.assertEqual([await self.code('amy@example.com', **where(1)), await self.code('amy@example.com', **where(2))], ['', 'soon'])
        self.assertEqual(len(self.asked), 1)                             # 還不能寄的時候，不用去問 Cloudflare
        with mock.patch.dict(Codes.NEAR, join=4):
            for i in range(3):
                self.assertEqual(await self.code(f'a{i}@example.com', **where(1)), '')
            self.assertEqual([await self.code('b@example.com', **where(1)), await self.code('b@example.com', **where(2))], ['letters', ''])
        self.assertEqual(len(self.post.letters), 5)
        self.assertEqual((await self.state())['join']['letters'], [5, 500])
        self.assertEqual(await self.code('c@example.com', human='bad', **where(3)), 'robot')                      # 沒有通過驗證的，不算次數
        self.assertEqual(await self.code('c@example.com', **where(3)), '')

    async def test_when_letters_cannot_be_sent(self):
        self.post.closed = True
        self.assertEqual(await self.join(), 'mail')
        self.assertEqual((await self.state())['mail'], {'at': int(self.clock), 'why': 'SMTPSenderRefused 451'})
        self.post.closed, self.post.nobody = False, {'typo@example.com'}
        self.assertEqual(await self.code('typo@example.com'), 'email')   # 沒有這個信箱
        self.clock += 61
        self.assertEqual((await self.code('amy@example.com'), (await self.state())['mail']), ('', None))

    async def test_as_many_as_want_to(self):
        """註冊不限制人數：同一個網路一直有人來、一天來了很多人、已經有很多人，都一樣。管理頁列不完的時候會說。"""
        self.proxies.tunnel = {'127.0.0.1'}
        home = {'CF_Connecting_IP': '203.0.113.7', 'CF_IPCountry': 'TW'}
        early = await self.join('early', **home)
        self.assertEqual((await early.post('/api/me/ask', **ASK))[0], 200)
        s = await self.state()
        self.assertEqual(([g['login'] for g in s['guests']], s['more']), (['early'], 0))
        with self.store.core.tx():
            for i in range(400):                                         # 都比 early 晚用過，也都是今天從同一個網路來的
                uid = self.store.core.run("INSERT INTO users(login,nick,state,created_at,seen_at) VALUES(?,'x','guest',?,?)", f'g{i}', self.clock, self.clock + 1 + i).lastrowid
                self.store.audit(f'u{uid}', 'join', net='TW 203.0.113.0/24')
        for i in range(7):
            self.assertIsInstance(await self.join(f'near{i}', **home), Browser)
        s = await self.state()
        self.assertEqual((len(s['guests']), s['more']), (GUESTS + 1, 408 - GUESTS - 1))
        self.assertEqual((s['guests'][0]['login'], s['guests'][-1]['login']), ('g399', 'early'))               # 新的在上面。等審核的不管多久以前來的，一定列得出來

    async def test_gone_after_a_month(self):
        quiet, waiting, no, back = [await self.join(n) for n in ('quiet', 'waiting', 'nope', 'back')]
        for f in waiting, no:
            await f.post('/api/me/ask', **ASK)
        await self.admin('refuse', who=no.uid)
        await self.user('zoe')
        self.clock += 20 * 86400
        self.assertEqual((await back.get('/api/me'))[0], 200)
        self.clock += 11 * 86400
        keeper.sweep(self.store)
        self.assertEqual([r[0] for r in self.store.core.all('SELECT login FROM users ORDER BY id')], ['waiting', 'back', 'zoe'])
        self.assertEqual(self.store.core.val('SELECT count(*) FROM asks'), 1)
        self.assertEqual((await back.get('/api/me'))[0], 200)


class Forgetting(Open):
    """忘記密碼，自己用 Email 重設；登入以後改 Email。"""

    async def reset(self, email='amy@example.com', code=None, password=OTHER):
        b = User(self)
        status, r = await b.post('/api/forgot', email=email, code=code or self.post.code(email), password=password)
        return b if status == 200 else r['error']

    async def test_a_new_password(self):
        f = await self.approved('amy')
        await self.delivered()
        self.clock += 61
        self.assertEqual(await self.code('Amy@example.com', 'from forgot', 'forgot'), '')
        m, code = self.post.letters[-1], self.post.code('amy@example.com')
        self.assertEqual((m['To'], m['Subject']), ('amy@example.com', f'IRL 中繼站：驗證碼 {code}'))
        self.assertIn('帳號「amy」的密碼', m.get_body(('plain',)).get_content())
        self.assertEqual(await self.reset(password='short'), 'password')
        self.assertEqual((await f.get('/api/me'))[0], 200)               # 還沒換好之前，什麼都沒有變
        g = await self.reset()
        self.assertEqual(((await g.me())['nick'], (await f.get('/api/me'))[0]), ('amy', 401))                     # 換好就登入了，其他裝置都登出
        self.assertEqual(await self.reset(code=code), 'code')            # 只能用一次
        for password, status in (PASSWORD, 401), (OTHER, 200):
            self.assertEqual((await Browser(self).post('/api/login', login='amy', password=password))[0], status)

    async def test_nobody_can_tell_who_is_here(self):
        await self.join('amy')
        self.clock += 61
        n = len(self.post.letters)
        self.assertEqual((await self.code('nobody@example.com', 'from forgot', 'forgot'), len(self.post.letters)), ('', n))              # 回答跟有帳號的一樣，但不會寄信給不認識的人
        self.assertEqual((await self.code('amy@example.com', 'from forgot', 'forgot'), len(self.post.letters)), ('', n + 1))
        self.assertEqual([await self.code(a, 'from forgot', 'forgot') for a in ('nobody@example.com', 'amy@example.com')], ['soon', 'soon'])
        self.assertEqual(await self.reset('nobody@example.com', self.accounts.codes._codes['forgot', 'nobody@example.com'][0]), 'code')
        slow = asyncio.Event()
        with mock.patch.object(self.accounts.mail, 'send', lambda *a, **v: slow.wait()):                          # 有沒有在寄信，從回答的快慢也看不出來
            self.clock += 61
            self.assertEqual((await asyncio.wait_for(Browser(self).post('/api/forgot/code', email='amy@example.com', human='from forgot'), 5))[0], 200)
            slow.set()
            await self.delivered()

    async def test_without_passing_the_check(self):
        """有些地方一直過不了 Cloudflare 的驗證，所以跟登入一樣，還是讓對方試幾次。"""
        await self.join('amy')
        self.clock += 61
        self.assertEqual(await self.code('amy@example.com', None, 'forgot'), '')
        self.assertIsInstance(await self.reset(), Browser)
        for i in range(self.site.turnstile.SPARE - 1):
            await self.site.turnstile.check('bad', 'forgot')
        self.assertEqual(await self.code('bob@example.com', None, 'forgot'), 'human')

    async def test_stopped_accounts(self):
        f = await self.approved('amy')
        await self.admin('disable', who=f.uid)
        for where in 'join', 'forgot':
            self.clock += 61
            self.assertEqual(await self.code('amy@example.com', f'from {where}', where), '')
            self.assertEqual(self.post.letters[-1]['Subject'], 'IRL 中繼站：這個 Email 的帳號已經停用')
        self.assertEqual(await self.reset(code=self.accounts.codes._codes['forgot', 'amy@example.com'][0]), 'code')
        await self.admin('delete', who=f.uid)
        self.clock += 61
        self.assertIsInstance(await self.join('amy'), Browser)           # 刪掉之後可以重新註冊

    async def test_only_when_letters_can_be_sent(self):
        self.conf.mail_key.unlink()
        self.assertEqual((await self.code('amy@example.com', 'from forgot', 'forgot'), self.asked), ('mail', []))

    async def change(self, f, to, code=None):
        status, r = await f.post('/api/me/email/code', email=to)
        await self.delivered()
        if status == 200:
            status, r = await f.post('/api/me/email', email=to, code=code or self.post.code(to.lower()))
            await self.delivered()
        return r.get('error') or r['email']

    async def test_change_the_address(self):
        f, bob = await self.join('amy'), await self.user('bob')
        self.assertIsNone((await bob.me())['email'])                     # 受邀請的人原本沒有
        self.assertEqual(await self.change(bob, 'Bob@example.com'), 'bob@example.com')
        m = self.post.letters[-1]
        self.assertEqual((m['To'], '有人想把「IRL 中繼站」帳號的 Email 設定成這個信箱' in m.get_body(('plain',)).get_content()), ('bob@example.com', True))
        self.assertEqual(await self.change(f, 'amy@example.com'), 'sameemail')
        self.assertEqual(await self.change(f, 'new@example.com', '000000' if self.post.code('new@example.com') != '000000' else '111111'), 'code')
        self.clock += 61
        self.assertEqual(await self.change(f, 'new@example.com'), 'new@example.com')
        self.assertEqual([m['Subject'] for m in self.post.to('amy@example.com')][-1], 'IRL 中繼站：你的 Email 已經更改')                 # 原本的信箱會收到通知
        self.assertEqual((await self.reset('amy@example.com', '123456'), (await f.me())['email']), ('code', 'new@example.com'))
        self.clock += 61
        self.assertEqual(await self.change(f, 'bob@example.com'), 'code')                   # 別人的：信寄給那個人，說已經有帳號了
        self.assertEqual((self.post.letters[-1]['To'], self.post.letters[-1]['Subject']), ('bob@example.com', 'IRL 中繼站：你已經有帳號了'))
        self.clock += 16 * 60
        self.assertEqual([(await bob.post(f'/api/me/{p}', email='x@example.com', code='1'))[1]['error'] for p in ('email/code', 'email')], ['again', 'again'])   # 要剛輸入過密碼

    async def test_the_phone_cannot_see_the_address(self):
        f = await self.approved('amy')
        await f.me()
        phone = User(self)
        d = (await f.post('/api/me/device', label='手機'))[1]
        self.assertEqual((await phone.post('/api/phone', code=d['web'].split('#')[1]))[0], 200)
        me = await phone.me()
        self.assertEqual((me['scope'], 'email' in me, 'mail' in me), ('phone', False, False))


class Telling(Open):
    """寄信通知：有新的申請告訴站長，結果告訴對方。"""

    def to_owner(self):
        return [(m['Subject'], m.get_body(('plain',)).get_content()) for m in self.post.to('support@irl.test')]

    async def test_new_asks(self):
        amy, bob, cat = [await self.join(n) for n in ('amy', 'bob', 'cat')]
        await self.accounts.report()
        self.assertEqual(self.to_owner(), [])                            # 只有註冊，還沒申請
        for f in amy, bob:
            await f.post('/api/me/ask', **ASK)
        await self.accounts.report()
        self.assertEqual(self.to_owner(), [])                            # 同一秒裡可能還有人送出，下一次再看
        self.clock += 60
        await self.accounts.report()
        [(title, text)] = self.to_owner()
        self.assertEqual(title, 'IRL 中繼站：有 2 件申請等你審核')
        self.assertIn('申請直播：amy、bob', text)
        self.assertIn('https://irl-admin.irl.test/', text)
        self.assertNotIn(ASK['twitch'], text)                            # 申請的內容不寫在信裡
        await cat.post('/api/me/ask', **ASK)
        self.clock += 60
        await self.accounts.report()
        self.assertEqual(len(self.to_owner()), 1)                        # 剛寄過，先等等
        self.clock += 600
        self.accounts._told = 0                                          # 中繼站重開過也一樣：已經說過的不會再說
        for _ in range(3):
            await self.accounts.report()
        self.assertEqual([t for t, _ in self.to_owner()][1:], ['IRL 中繼站：有 1 件申請等你審核'])
        await self.admin('refuse', who=cat.uid)
        await cat.post('/api/me/ask', **ASK)                             # 改過再送出，會再說一次
        self.clock += 601
        self.post.closed = True
        await self.accounts.report()
        self.assertEqual(len(self.to_owner()), 2)
        self.post.closed = False
        self.clock += 601
        await self.accounts.report()
        self.assertEqual(len(self.to_owner()), 3)                        # 上次沒寄出去的，之後補寄

    async def test_another_mailbox(self):
        """站長可以把通知改寄到平常收信的信箱，不用再轉寄。一件申請只寄一封，而且只寄到一個地方。"""
        at = lambda box: [m['Subject'].partition('：')[2] for m in self.post.to(box)]  # noqa: E731
        self.assertEqual((await self.admin('join', notice='owner@irl'))[1], {'error': 'email'})
        self.post.closed = True
        self.assertEqual((await self.admin('join', notice='owner@irl.test'))[1], {'error': 'mail'})
        self.post.closed = False
        self.assertEqual(self.accounts.desk(), 'support@irl.test')       # 寄不到的話不換
        self.assertEqual((await self.admin('join', notice=' Owner@irl.test '))[0], 200)
        self.assertEqual((at('owner@irl.test'), at('support@irl.test')), (['申請的通知會寄到這裡'], []))
        amy = await self.join('amy')
        await amy.post('/api/me/ask', **ASK)
        self.clock += 60
        for _ in range(3):
            await self.accounts.report()
        self.assertEqual((at('owner@irl.test')[1:], at('support@irl.test')), (['有 1 件申請等你審核'], []))
        self.assertEqual((await self.admin('join', notice=''))[0], 200)  # 留空：又寄到 .env 寫的那一個
        self.assertEqual((self.accounts.desk(), at('support@irl.test')), ('support@irl.test', ['申請的通知會寄到這裡']))

    async def test_the_answer(self):
        amy, bob = await self.join('amy'), await self.join('bob')
        await amy.post('/api/me/ask', **ASK, lang='cn')
        await bob.post('/api/me/ask', **ASK)
        self.assertEqual((await self.admin('approve', who=amy.uid))[0], 200)
        self.assertEqual((await self.admin('refuse', who=bob.uid, reason='請寫清楚頻道名稱'))[0], 200)
        await self.delivered()
        yes, no = (self.post.to(f'{n}@example.com')[-1] for n in ('amy', 'bob'))
        self.assertEqual((yes['Subject'], no['Subject']), ('IRL 中转站：你可以开始直播了', 'IRL 中繼站：你的申請沒有通過'))                      # 照申請時用的語言
        self.assertIn('請寫清楚頻道名稱', no.get_body(('plain',)).get_content())
        s = await self.state()
        self.assertEqual((s['users'][0]['email'], s['guests'][0]['email']), ('amy@example.com', 'bob@example.com'))

    async def test_stopped_and_back(self):
        f = await self.approved()
        await f.post('/api/me/settings', lang='cn')
        self.assertEqual((await self.admin('bar', who=f.uid, reason='這週主機要維修'))[0], 200)
        self.assertEqual((await self.state())['users'][0]['barred'], '這週主機要維修')
        self.assertEqual((await self.admin('approve', who=f.uid))[0], 200)
        self.assertIsNone((await self.state())['users'][0]['barred'])
        await self.admin('bar', who=f.uid)
        await self.delivered()
        letters = [(m['Subject'], m.get_body(('plain',)).get_content()) for m in self.post.to('amy@example.com')[-3:]]
        self.assertEqual([t for t, _ in letters], ['IRL 中转站：你的直播已经暂停', 'IRL 中转站：你可以开始直播了', 'IRL 中转站：你的直播已经暂停'])               # 照網站現在用的語言
        self.assertEqual(['這週主機要維修' in x for _, x in letters], [True, False, False])
        self.assertNotIn('{', ''.join(x for _, x in letters))
        self.assertTrue((await f.me())['nick'])                          # 還是可以用自己的帳號

    async def test_no_address(self):
        """沒有 Email 的人，或還不能寄信的時候，審核照常。"""
        f = await self.join('amy')
        await f.post('/api/me/ask', **ASK)
        self.store.core.run('UPDATE users SET email=NULL')
        n = len(self.post.letters)
        self.assertEqual((await self.admin('refuse', who=f.uid))[0], 200)
        self.conf.mail_key.unlink()
        self.store.core.run("UPDATE users SET email='amy@example.com'")
        self.assertEqual((await self.admin('approve', who=f.uid))[0], 200)
        await self.delivered()
        self.assertEqual(len(self.post.letters), n)


class Looking(Open):
    """只註冊、還不能直播的人。"""

    async def test_can_do_only_what_is_listed(self):
        f, seen = await self.join(), set()
        for route in self.site.app().router.routes():
            path = route.resource.canonical
            if route.method == 'HEAD' or not path.startswith('/api/me'):
                continue
            what = f'{route.method} {path}'
            if what in MAY:
                seen.add(what)
            else:
                self.assertEqual(await f.call(route.method, path, {} if route.method == 'POST' else None), (403, {'error': 'guest'}), what)
        self.assertEqual((seen, (await f.ws())[1]), (MAY, 403))
        for path in '/api/state', '/api/approve', '/api/join2':
            self.assertEqual((await f.get(path))[0], 404)
        self.assertEqual((self.store.core.val('SELECT count(*) FROM channels'), list(self.conf.db.glob('user-*'))), (0, []))      # 沒有頻道，也沒有自己的檔案
        g = await self.user('bob')
        self.assertEqual(self.config().count('  live/'), 1)              # 設定檔裡只有能直播的人
        self.assertIn(f'  live/{g.code}:', self.config())

    async def test_what_they_are_told(self):
        f = await self.join()
        status, me = await f.get('/api/me')
        self.assertEqual((status, set(me)), (200, {'guest', 'nick', 'login', 'email', 'mail', 'scope', 'csrf', 'fresh', 'ask', 'full', 'contact', 'follow', 'build'}))
        self.assertEqual((me['nick'], me['ask'], me['full'], me['scope'], me['contact']), ('amy', None, False, 'full', 'support@irl.test'))
        status, got = await f.get('/api/me/features')
        real = (await (await self.user('bob')).get('/api/me/features'))[1]
        self.assertEqual((status, set(got), got['features'], got['cities']), (200, set(real), real['features'], real['cities']))      # 跟新的使用者第一次看到的一樣
        self.assertFalse((self.conf.db / f'user-{f.uid}.db').exists())

    async def test_their_own_account(self):
        f = await self.join()
        self.clock += 16 * 60
        self.assertEqual((await f.post('/api/me/password', password=OTHER))[1]['error'], 'again')
        self.assertEqual((await f.post('/api/me/again', password=PASSWORD))[0], 200)
        self.assertEqual((await f.post('/api/me/password', password=OTHER))[0], 200)
        g = Browser(self)
        self.assertEqual((await g.post('/api/login', login=' Amy@Example.com ', password=OTHER))[0], 200)       # 用 Email 登入也可以
        await g.me()
        kind, link = (await self.admin('again', who=f.uid))[1].values()  # 忘記密碼時，一樣可以請站長給連結
        self.assertEqual((kind, (await Browser(self).post('/api/reset', code=link.split('#')[1], password=PASSWORD))[0], (await g.get('/api/me'))[0]), ('reset', 200, 401))
        await f.post('/api/login', login='amy', password=PASSWORD)
        await f.me()
        self.assertEqual((await f.post('/api/me/logout'))[0], 200)
        self.assertEqual((await f.get('/api/me'))[0], 401)

    async def test_leave(self):
        f = await self.join()
        await f.post('/api/me/ask', **ASK)
        self.clock += 16 * 60
        self.assertEqual((await f.post('/api/me/leave'))[1]['error'], 'again')
        await f.post('/api/me/again', password=PASSWORD)
        self.assertEqual((await f.post('/api/me/leave'))[0], 200)
        self.assertEqual((await f.get('/api/me'))[0], 401)
        for table in 'users', 'asks', 'sessions':
            self.assertEqual(self.store.core.val(f'SELECT count(*) FROM {table}'), 0, table)
        self.assertNotIn('amy', str([tuple(r) for r in self.store.core.all('SELECT * FROM audit_log')]))
        self.assertGreater((await self.join('amy')).uid, f.uid)          # 可以再註冊，但編號不會重複使用

    async def test_not_all_day(self):
        f, bob = await self.join(), await self.user('bob')
        for _ in range(PACE):
            self.assertEqual((await f.post('/api/me/again', password=PASSWORD))[0], 200)
        status, r = await f.post('/api/me/again', password=PASSWORD)
        self.assertEqual((status, r), (429, {'error': 'wait', 'seconds': 3600}))
        for _ in range(PACE + 1):                                        # 能直播的人沒有這個限制
            self.assertEqual((await bob.post('/api/me/again', password=PASSWORD))[0], 200)
        self.clock += 3600
        self.assertEqual((await f.post('/api/me/again', password=PASSWORD))[0], 200)


class Asking(Open):
    async def test_from_asking_to_streaming(self):
        f = await self.join()
        status, me = await f.post('/api/me/ask', **ASK, lang='cn')
        self.assertEqual((status, me['ask']), (200, {'at': int(self.clock), 'twitch': 'amy_tw', 'about': '週末騎車， 用手機直播', 'contact': 'Discord：amy#1234', 'answer': '', 'reason': ''}))
        self.assertEqual((await self.state())['guests'], [{'who': f.uid, 'login': 'amy', 'email': 'amy@example.com', 'at': int(self.clock), 'seen': int(self.clock), 'country': '', 'ask': me['ask']}])
        self.assertEqual(await self.admin('approve', who=f.uid), (200, {'ok': True}))
        me = await f.me()                                                # 不用重新登入，就是完整的網站了
        self.assertEqual((me.get('guest'), me['nick'], me['mode'], me['settings'], me['region']), (None, 'amy', 'relay', {'lang': 'cn', 'china': False, 'twitch': 'amy_tw', 'orders': False}, 'out'))
        self.assertEqual((await f.post('/api/me/target', key=KEY))[0], 200)
        status, d = await f.post('/api/me/device', label='手機')
        self.assertEqual((status, d['srt']['streamid'].split(':')[1] in self.config()), (200, True))
        self.assertIsNotNone((await f.ws())[0])
        s = await self.state()
        self.assertEqual((s['guests'], s['users'][0]['nick'], s['users'][0]['ask']['contact']), ([], 'amy', 'Discord：amy#1234'))
        for path in '/api/me/ask', '/api/me/leave':                      # 已經能直播的人用不到
            self.assertEqual((await f.post(path, **ASK))[1]['error'], 'member')
        self.assertEqual([(a['actor'], a['action']) for a in self.store.core.all("SELECT * FROM audit_log WHERE action IN ('join','ask','approve') ORDER BY id")],
                         [(f'u{f.uid}', 'join'), (f'u{f.uid}', 'ask'), ('admin', 'approve')])

    async def test_allowed_without_asking(self):
        """站長可以直接讓只註冊的人直播，不用等對方申請。"""
        amy, bob = await self.join('amy'), await self.join('bob')
        self.assertEqual((await self.admin('approve', who=amy.uid))[0], 200)
        self.assertEqual((await self.admin('approve', who=bob.uid, region='cn'))[0], 200)
        self.assertEqual([(await f.me())['settings'] for f in (amy, bob)],
                         [{'lang': None, 'china': False, 'twitch': '', 'orders': False}, {'lang': 'cn', 'china': True, 'twitch': '', 'orders': False}])       # 還不知道語言的，網站會自己補上
        s = await self.state()
        self.assertEqual((s['guests'], [(u['nick'], u['region'], u['ask'], u['barred']) for u in s['users']]), ([], [('amy', 'out', None, None), ('bob', 'cn', None, None)]))
        await self.delivered()
        self.assertEqual([self.post.to(f'{n}@example.com')[-1]['Subject'] for n in ('amy', 'bob')], ['IRL 中繼站：你可以開始直播了', 'IRL 中转站：你可以开始直播了'])
        self.assertIn(amy.uid, [c['user_id'] for c in self.engine.channels()])
        self.assertEqual((await amy.post('/api/me/device', label='手機'))[0], 200)

    async def test_mainland_china(self):
        f = await self.approved(region='cn')
        me = await f.me()
        self.assertEqual((me['region'], me['settings']['china'], me['settings']['lang']), ('cn', True, 'tw'))

    async def test_refused_and_again(self):
        f = await self.join()
        await f.post('/api/me/ask', **ASK)
        self.assertEqual((await self.admin('refuse', who=f.uid, reason='  請寫清楚\n頻道名稱 '))[0], 200)
        self.assertEqual([(await f.me())['ask'][k] for k in ('answer', 'reason')], ['no', '請寫清楚 頻道名稱'])
        self.assertEqual((await self.admin('refuse', who=f.uid))[0], 404)                  # 已經回過了
        self.assertEqual((await f.post('/api/me/ask', **{**ASK, 'twitch': 'amy_new'}))[0], 200)
        self.assertEqual([(await f.me())['ask'][k] for k in ('answer', 'reason', 'twitch')], ['', '', 'amy_new'])
        await self.admin('refuse', who=f.uid)
        self.assertEqual((await self.admin('approve', who=f.uid))[0], 200)                 # 說了不同意，後來改變主意也可以

    async def test_bad_asks(self):
        f = await self.join()
        for change, error in ({'agree': 'yes'}, 'agree'), ({'twitch': 'https://twitch.tv/amy'}, 'room'), ({'twitch': ''}, 'room'), ({'about': ' \n '}, 'about'), ({'about': 'x' * 301}, 'about'), ({'contact': 'x' * 101}, 'contact'):
            self.assertEqual((await f.post('/api/me/ask', **{**ASK, **change}))[1]['error'], error, change)
        self.assertIsNone((await f.me())['ask'])
        self.store.core.run('UPDATE users SET email=NULL')
        self.assertEqual((await f.post('/api/me/ask', **{**ASK, 'contact': ' '}))[1]['error'], 'contact')         # 沒有 Email 的人，要寫別的聯絡方式
        self.store.core.run("UPDATE users SET email='amy@example.com'")
        for _ in range(accounts.ASKS):
            self.assertEqual((await f.post('/api/me/ask', **ASK))[0], 200)
        self.assertEqual((await f.post('/api/me/ask', **ASK))[1]['error'], 'later')
        self.clock += 86401
        self.assertEqual((await f.post('/api/me/ask', **{**ASK, 'contact': ''}))[0], 200)
        self.assertEqual((await f.me())['ask']['contact'], '')           # 有 Email 就聯絡得到，可以不寫

    async def test_places(self):
        for name in 'amy', 'bob':
            await self.user(name)
        await self.admin('invite', nick='cat')                           # 還沒接受邀請的也占一個名額
        f = await self.join('dan')
        await f.post('/api/me/ask', **ASK)
        self.assertEqual(((await f.me())['full'], (await self.admin('approve', who=f.uid))[1]['error']), (True, 'full'))
        self.assertEqual((await f.me())['ask']['answer'], '')            # 還在等，沒有變成一半
        for slots in 0, SLOTS + 1, '4', True, 4.0:
            self.assertEqual((await self.admin('join', slots=slots))[1]['error'], 'slots', slots)
        self.assertEqual((await self.admin('join', slots=4))[0], 200)
        self.assertEqual(((await f.me())['full'], (await self.state())['join']['slots']), (False, 4))
        self.assertEqual((await self.admin('approve', who=f.uid, region='mars'))[1]['error'], 'region')
        r = await asyncio.gather(*[self.admin('approve', who=f.uid) for _ in range(3)])      # 連按好幾下
        self.assertEqual(sorted(s for s, _ in r), [200, 404, 404])
        self.assertEqual((await self.admin('invite', nick='eve'))[1]['error'], 'full')
        self.assertEqual((await self.admin('bar', who=f.uid))[0], 200)                     # 暫停的人不占名額
        self.assertEqual((await self.admin('invite', nick='eve'))[0], 200)
        self.assertEqual((await self.admin('approve', who=f.uid))[1]['error'], 'full')     # 要恢復的話，得先有空位
        self.assertEqual((await self.state())['users'][-2]['barred'], '')

    async def test_admin_can_delete(self):
        f, g = await self.join('amy'), await self.approved('bob')
        self.assertEqual((await self.admin('delete', who=f.uid))[0], 200)
        self.assertEqual((await f.get('/api/me'))[0], 401)
        self.assertEqual((await self.admin('delete', who=g.uid))[0], 404)                  # 能直播的要先停用
        h = await self.join('cat')
        for what in 'disable', 'reset', 'quota', 'bar':
            self.assertEqual((await self.admin(what, who=h.uid, gb=5))[0], 404, what)

    async def test_country_and_no_secrets(self):
        self.proxies.tunnel = {'127.0.0.1'}
        f = await self.join('amy', CF_Connecting_IP='203.0.113.77', CF_IPCountry='TW')
        await f.post('/api/me/ask', {'CF_Connecting_IP': '203.0.113.77', 'CF_IPCountry': 'TW'}, **ASK)
        s = await self.state()
        self.assertEqual(s['guests'][0]['country'], 'TW')
        self.assertNotIn('203.0.113', json.dumps(s))
        self.assertEqual((s['join']['link'], s['join']['most']), ('https://live.irl.test/', SLOTS))


class Upgrade(World):
    def test_v160_database(self):
        root = self.root / 'old'
        root.mkdir()
        with sqlite3.connect(root / 'core.db') as con:
            con.executescript(''.join(f'{s};' for s in store.CORE[:2]) + 'PRAGMA user_version=2;')
            con.execute("INSERT INTO nodes(id,host) VALUES('hk1','hk1.irl.test')")
            for uid in 1, 2, 3, 4:
                con.execute("INSERT INTO users(id,login,nick,pw,state,region,created_at) VALUES(?,?,?,'pw','active','cn',?)", (uid, f'u{uid}', f'n{uid}', 100 + uid))
                con.execute("INSERT INTO channels(user_id,code,node_id,pub_pass,read_pass) VALUES(?,?,'hk1','p','r')", (uid, f'code{uid}'))
                con.execute("INSERT INTO keys(user_id,kind,name,hash,label,created_at) VALUES(?,'publish',?,?,'x',1)", (uid, f'k{uid}', f'h{uid}'))
            for uid in 1, 4:                                              # 最後面的那一個已經刪掉了
                for table, col in ('keys', 'user_id'), ('channels', 'user_id'), ('users', 'id'):
                    con.execute(f'DELETE FROM {table} WHERE {col}=?', (uid,))
            had = {t: con.execute(f'SELECT * FROM {t} ORDER BY 1').fetchall() for t in ('users', 'channels', 'keys')}
        con.close()
        new = Store(root)
        self.addCleanup(new.close)
        self.assertEqual([tuple(r)[:7] for r in new.core.all('SELECT * FROM users ORDER BY id')], had['users'])
        for t in 'channels', 'keys':
            self.assertEqual([tuple(r)[:len(had[t][0])] for r in new.core.all(f'SELECT * FROM {t} ORDER BY 1')], had[t], t)
        self.assertEqual((new.core.val('PRAGMA user_version'), new.core.val('PRAGMA foreign_keys'), new.core.all('PRAGMA foreign_key_check')), (len(store.CORE), 1, []))
        self.assertEqual(new.core.run("INSERT INTO users(nick,created_at) VALUES('x',1)").lastrowid, 5)       # 4 號的編號不能再用
        new.core.run('DELETE FROM users WHERE id=2')                      # 刪人的時候，其他的還是要跟著刪
        self.assertEqual([r[0] for r in new.core.all('SELECT user_id FROM keys')], [3])
        with sqlite3.connect(root / f'core.db.before-v{len(store.CORE)}') as con:          # 要退回 v1.6.0 時用這一份
            self.assertEqual((con.execute('PRAGMA user_version').fetchone()[0], con.execute('SELECT * FROM users ORDER BY 1').fetchall()), (2, had['users']))
        con.close()

    def test_v170_database(self):
        root = self.root / 'v170'
        root.mkdir()
        with sqlite3.connect(root / 'core.db') as con:
            con.executescript(''.join(f'{s};' for s in store.CORE[:3]) + 'PRAGMA user_version=3;')
            for uid, state in enumerate(('guest', 'invited', 'active', 'disabled'), 1):
                con.execute('INSERT INTO users(id,login,nick,pw,state,created_at,seen_at) VALUES(?,?,?,?,?,?,?)', (uid, f'u{uid}', f'n{uid}', 'pw', state, uid, uid))
            had = con.execute('SELECT * FROM users ORDER BY id').fetchall()
        con.close()
        new = Store(root)
        self.addCleanup(new.close)
        self.assertEqual([tuple(r) for r in new.core.all('SELECT * FROM users ORDER BY id')], [(*r, None) for r in had])      # 都還沒有 Email，也不會互相衝突
        new.core.run("UPDATE users SET email='a@b.tw' WHERE id=1")
        with self.assertRaises(sqlite3.IntegrityError):
            new.core.run("UPDATE users SET email='a@b.tw' WHERE id=2")

    def test_v180_database(self):
        root = self.root / 'v180'
        root.mkdir()
        with sqlite3.connect(root / 'core.db') as con:
            con.executescript(''.join(f'{s};' for s in store.CORE[:4]) + "PRAGMA user_version=4;INSERT INTO nodes(id,host) VALUES('hk1','hk1.irl.test');INSERT INTO users(id,nick,state,created_at) VALUES(1,'n','active',1);"
                              "INSERT INTO channels(user_id,code,node_id,pub_pass,read_pass) VALUES(1,'code1','hk1','p','r');")
        con.close()
        new = Store(root)
        self.addCleanup(new.close)
        self.assertEqual([tuple(r) for r in new.core.all('SELECT code,barred FROM channels')], [('code1', None)])                 # 本來能直播的，還是能直播

    def test_broken_references_stop_the_upgrade(self):
        root = self.root / 'broken'
        root.mkdir()
        with sqlite3.connect(root / 'core.db') as con:
            con.executescript(''.join(f'{s};' for s in store.CORE[:2]) + "PRAGMA user_version=2;INSERT INTO targets VALUES(77,'twitch','x','y',1);")
        con.close()
        with self.assertRaises(sqlite3.IntegrityError):
            Store(root)                                                   # 先停下來，不要用對不起來的資料
        with sqlite3.connect(root / 'core.db') as con:                    # 停在原來的樣子
            self.assertEqual(con.execute('PRAGMA user_version').fetchone()[0], 2)
        con.close()


if __name__ == '__main__':
    unittest.main()

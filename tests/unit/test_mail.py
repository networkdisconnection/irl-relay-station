"""寄信和驗證碼。寄信的伺服器是替身（post.py），但是加密、登入、信的格式都是真的。"""
import asyncio
import re
import string
import unittest

from support import MAIL_TOKEN, World, mock
from relay import mail
from relay.errors import Refused
from relay.mail import Codes, address, letter, trouble

AMY = 'amy@example.com'


class Sending(World):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.mailing()
        self.mail = self.accounts.mail

    async def refused(self, *a, **v):
        with self.assertRaises(Refused) as e:
            await self.mail.send(*a, **v)
        return e.exception.code

    def no_secrets(self):
        """紀錄裡沒有收件人，也沒有權杖和驗證碼。"""
        for secret in AMY, MAIL_TOKEN, '042917', 'irl.test is':
            self.assertNotIn(secret, '\n'.join(self.logged))

    async def test_a_letter(self):
        await self.mail.send(AMY, 'tw', 'join', code='042917')
        [m] = self.post.letters
        self.assertEqual((m['To'], m['From'], m['Reply-To'], m['Subject'], m['Auto-Submitted']),
                         (AMY, 'IRL 中繼站 <live@irl.test>', 'support@irl.test', 'IRL 中繼站：驗證碼 042917', 'auto-generated'))
        self.assertRegex(m['Message-ID'], r'^<[^>]+@irl\.test>$')
        plain, rich = (m.get_body((kind,)).get_content() for kind in ('plain', 'html'))
        self.assertIn('\n042917\n', plain)
        self.assertIn('>042917<', rich)
        self.assertEqual((self.post.code(AMY), self.post.tokens, self.mail.bad), ('042917', [MAIL_TOKEN], None))
        await self.mail.send(AMY, 'cn', 'no', login='amy', reason='<b>請寫清楚</b> & 再試', link='https://live.irl.test/')
        self.assertEqual((self.post.letters[1]['Subject'], self.post.letters[1]['From']), ('IRL 中转站：你的申请没有通过', 'IRL 中转站 <live@irl.test>'))
        self.assertIn('&lt;b&gt;請寫清楚&lt;/b&gt; &amp; 再試', self.post.letters[1].get_body(('html',)).get_content())
        self.no_secrets()

    async def test_only_after_the_certificate_is_checked(self):
        """假的伺服器拿不到權杖。"""
        with mock.patch.object(mail, 'tls', mail.ssl.create_default_context):
            self.assertEqual(await self.refused(AMY, 'tw', 'join', code='042917'), 'mail')
        self.assertEqual((self.mail.bad[1], self.post.tokens, self.post.letters), ('SSLCertVerificationError', [], []))
        self.post.plain = True                    # 說自己不會加密的伺服器也不行
        self.assertEqual(await self.refused(AMY, 'tw', 'join', code='042917'), 'mail')
        self.assertEqual((self.mail.bad[1], self.post.tokens, self.post.letters), ('SMTPNotSupportedError', [], []))
        self.no_secrets()

    async def test_when_it_goes_wrong(self):
        (self.root / 'mail.key').write_text('WRONGTOKEN')
        self.assertEqual((await self.refused(AMY, 'tw', 'join', code='042917'), self.mail.bad), ('mail', (int(self.clock), 'SMTPAuthenticationError 535')))
        (self.root / 'mail.key').write_text(MAIL_TOKEN)
        self.post.closed = True
        self.assertEqual((await self.refused(AMY, 'tw', 'join', code='042917'), self.mail.bad[1]), ('mail', 'SMTPSenderRefused 451'))
        self.post.closed = False
        await self.mail.send(AMY, 'tw', 'join', code='042917')
        self.assertIsNone(self.mail.bad)          # 又寄得出去了
        self.post.nobody = {AMY}                  # 沒有這個信箱：是地址打錯，不是寄信有問題
        self.assertEqual((await self.refused(AMY, 'tw', 'join', code='042917'), self.mail.bad), ('email', None))
        self.post.nobody, self.post.busy = set(), {AMY}      # 暫時不收：地址沒有錯，要讓站長看得到
        self.assertEqual((await self.refused(AMY, 'tw', 'join', code='042917'), self.mail.bad[1]), ('mail', 'SMTPRecipientsRefused 450'))
        await self.post.stop()
        self.mail.soon(AMY, 'tw', 'join', code='042917')      # 背景寄的不會丟錯誤，但管理頁看得到
        await self.delivered()
        self.assertEqual(self.mail.bad[1], 'ConnectionRefusedError')
        self.no_secrets()

    async def test_the_goodbye_does_not_matter(self):
        """信已經收下了，道別時才出錯：不能當成沒寄到，不然等一下會再寄一封一樣的。"""
        for n, rude in enumerate(['gone', '421 too busy', 'what?'], 1):
            with self.subTest(rude=rude):
                self.post.rude = rude
                await self.mail.send(AMY, 'tw', 'join', code='042917')
                self.assertEqual((len(self.post.letters), self.mail.bad), (n, None))

    async def test_only_when_it_is_set_up(self):
        self.assertTrue(self.mail.ready)
        for k in 'mail_host', 'mail_from':
            was = getattr(self.conf, k)
            object.__setattr__(self.conf, k, '')
            self.assertFalse(self.mail.ready, k)
            object.__setattr__(self.conf, k, was)
        self.conf.mail_key.unlink()
        self.assertFalse(self.mail.ready)
        self.assertEqual(await self.refused(AMY, 'tw', 'join', code='042917'), 'mail')
        self.mail.soon(AMY, 'tw', 'join', code='042917')
        self.assertEqual((self.mail._going, self.post.letters), (set(), []))

    async def test_two_at_a_time(self):
        now = most = 0

        def slow(*a):
            nonlocal now, most
            now += 1
            most = max(most, now)
            mail.time.sleep(.05)
            now -= 1
        with mock.patch.object(mail, 'post', slow):
            await asyncio.gather(*[self.mail.send(f'{n}@example.com', 'tw', 'join', code='042917') for n in range(6)])
        self.assertEqual(most, 2)

    async def test_in_order(self):
        """寄給同一個人的照順序到：剛暫停又恢復，最後收到的不能是「暫停」。別人的信不用等。"""
        came, hold = [], [.3]                                       # 只有第一封特別慢

        def slow(conf, secret, to, letter):
            mail.time.sleep(hold.pop() if hold else 0)
            came.append((to, letter[1].partition('：')[2]))
        with mock.patch.object(mail, 'post', slow):
            for to, what in (AMY, 'stop'), (AMY, 'yes'), ('bob@example.com', 'yes'), (AMY, 'stop'):
                self.mail.soon(to, 'tw', what, login='x', reason=None, link='https://live.irl.test/')
            await self.delivered()
        self.assertEqual([x for to, x in came if to == AMY], ['你的直播已經暫停', '你可以開始直播了', '你的直播已經暫停'])
        self.assertEqual(came[0][0], 'bob@example.com')
        self.assertEqual(len(self.mail._each), 0)                    # 寄完就不留

    async def test_before_the_token_is_kept(self):
        """ctl mail：登入得進去，而且真的寄得出去，才存起來。"""
        look = lambda *a: asyncio.to_thread(trouble, self.conf, *a)  # noqa: E731
        self.assertEqual((await look(MAIL_TOKEN), self.post.letters), ('', []))
        self.assertEqual(await look(MAIL_TOKEN, 'support@irl.test'), '')
        self.assertEqual((self.post.letters[0]['To'], self.post.letters[0]['Subject']), ('support@irl.test', 'IRL 中繼站：測試信'))
        self.assertIn('不接受這個權杖。請確認它是幫 live@irl.test 產生的', await look('WRONGTOKEN', 'support@irl.test'))
        self.post.closed = True
        self.assertIn('不肯寄：SMTPSenderRefused 451', await look(MAIL_TOKEN, 'support@irl.test'))
        await self.post.stop()
        self.assertIn('連不到寄信的伺服器 localhost', await look(MAIL_TOKEN))
        self.assertEqual(len(self.post.letters), 1)


class Words(unittest.TestCase):
    def test_both_languages(self):
        """兩種語言的每一封信，要填的東西一樣，而且都有填到。"""
        v = {'code': '042917', 'login': 'amy', 'link': 'https://live.irl.test/', 'reason': '說明', 'n': 2, 'names': 'amy、bob'}
        fields = lambda x: sorted(f for part in (x[0], *x[1]) for _, f, *_ in string.Formatter().parse(part) if f)  # noqa: E731
        letters = {lang: {k: x for k, x in words.items() if isinstance(x, tuple)} for lang, words in mail.LETTERS.items()}
        self.assertEqual(letters['tw'].keys() - letters['cn'].keys(), {'asked', 'test', 'notice'})      # 這幾封只寄給站長
        for lang, found in letters.items():
            for what, x in found.items():
                self.assertEqual(fields(x), fields(letters['tw'][what]), (lang, what))
                self.assertEqual(('{link}' in x[1]), what in mail.LETTERS[lang]['open'], (lang, what))
                for text in letter(lang, what, **v):
                    self.assertNotRegex(text, r'\{\w+\}')
        self.assertNotIn('說明', letter('tw', 'no', **{**v, 'reason': ''})[2])

    def test_addresses(self):
        for good, kept in (' Amy@Example.COM ', 'amy@example.com'), ("o'neil+irl@mail.example.co.uk", "o'neil+irl@mail.example.co.uk"), ('a@b.tw', 'a@b.tw'):
            self.assertEqual(address(good), kept)
        for bad in '', 'amy', 'amy@', '@example.com', 'amy@localhost', 'a b@example.com', 'amy@example.com\nBcc: x@y.z', 'amy@-a.com', 'amy@exa_mple.com', '<amy@example.com>', 'amy@example.com, bob@example.com', 'x' * 65 + '@example.com', 'a@' + 'b.' * 130 + 'com', None, 5, ['a@b.tw']:
            with self.assertRaises(Refused, msg=repr(bad)[:40]) as e:
                address(bad)
            self.assertEqual(e.exception.code, 'email')


class Numbers(unittest.TestCase):
    def setUp(self):
        self.t = 1000.0
        self.codes = Codes(lambda: self.t)

    def wrong(self, *a):
        with self.assertRaises(Refused) as e:
            self.codes.check(*a)
        return e.exception.code

    def limit(self, *a):
        try:
            self.codes.new(*a)
        except Refused as e:
            return e.code

    def test_one_code(self):
        code = self.codes.new('join', AMY, 'net')
        self.assertRegex(code, r'^\d{6}$')
        for _ in range(2):                        # 對的話可以再用一次：帳號的名稱可能要重選
            self.codes.check('join', AMY, code)
        wide = ''.join(chr(ord(c) - ord('0') + ord('０')) for c in code)
        self.codes.check('join', AMY, f' {code[:3]}-{code[3:]} ')
        self.codes.check('join', AMY, wide)       # 用中文輸入法打的
        for what in ('forgot', AMY, code), ('join', 'bob@example.com', code), ('join', AMY, ''), ('join', AMY, None):
            self.assertEqual(self.wrong(*what), 'code')
        self.codes.done('join', AMY)
        self.assertEqual(self.wrong('join', AMY, code), 'code')

    def test_five_tries(self):
        code = self.codes.new('join', AMY, 'net')
        other = f'{(int(code) + 1) % 10 ** 6:06}'
        for _ in range(Codes.TRIES):
            self.assertEqual(self.wrong('join', AMY, other), 'code')
        self.assertEqual(self.wrong('join', AMY, code), 'code')           # 猜完了，對的也不能用
        self.t += 61
        self.codes.check('join', AMY, self.codes.new('join', AMY, 'net'))

    def test_a_quarter_of_an_hour(self):
        code = self.codes.new('join', AMY, 'net')
        self.t += 899
        self.codes.check('join', AMY, code)
        self.t += 1
        self.assertEqual(self.wrong('join', AMY, code), 'code')

    def test_a_new_one_replaces_the_old_one(self):
        codes = set()
        while len(codes) < 2:                     # 兩次剛好一樣的機會是百萬分之一
            self.t += 86401
            codes = {self.codes.new('join', AMY, 'net')}
            self.t += 61
            last = self.codes.new('join', AMY, 'net')
            codes.add(last)
        [old] = codes - {last}
        self.assertEqual(self.wrong('join', AMY, old), 'code')
        self.codes.check('join', AMY, last)

    def test_not_too_many(self):
        self.assertIsNone(self.limit('join', AMY, 'a'))
        with self.assertRaises(Refused) as e:
            self.codes.allow('forgot', AMY, 'b')  # 換一種也一樣：都是寄到同一個信箱
        self.assertEqual((e.exception.code, e.exception.extra), ('soon', {'seconds': 61}))
        for i in range(Codes.SAME - 1):
            self.t += 61
            self.assertIsNone(self.limit('join', AMY, f'n{i}'))
        self.t += 61
        self.assertEqual(self.limit('join', AMY, 'z'), 'later')
        for i in range(Codes.NEAR['join']):
            self.assertIsNone(self.limit('join', f'x{i}@example.com', 'near'))
        self.assertEqual([self.limit('join', 'y@example.com', 'near'), self.limit('join', 'y@example.com', 'far')], ['letters', None])
        for i in range(Codes.NEAR['forgot']):     # 同一個網路有人一直註冊，還是可以重設密碼
            self.assertIsNone(self.limit('forgot', f'w{i}@example.com', 'near'))
        self.assertEqual(self.limit('forgot', 'v@example.com', 'near'), 'letters')
        n = 0
        while self.limit('join', f'm{n}@example.com', f'net {n}') is None:
            n += 1
        self.assertEqual((n + Codes.SAME + Codes.NEAR['join'] + 1, len(self.codes.recent('join'))), (Codes.MOST['join'],) * 2)
        self.assertGreater(Codes.MOST['join'], 450)                      # 註冊不限制人數，寄信的上限也要夠寬
        self.assertIsNone(self.limit('forgot', 'late@example.com', 'late'))                # 重設密碼的另外算
        self.t += 86401
        self.assertIsNone(self.limit('join', AMY, 'near'))
        self.assertEqual((len(self.codes._sent), len(self.codes._codes)), (1, 1))          # 舊的都清掉了

    def test_looks_random(self):
        found = {self.codes.new('join', f'a{i}@example.com', f'n{i}') for i in range(90)}
        self.assertGreater(len(found), 85)
        self.assertTrue(all(re.fullmatch(r'\d{6}', c) for c in found))


if __name__ == '__main__':
    unittest.main()

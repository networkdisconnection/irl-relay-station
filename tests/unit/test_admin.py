"""管理頁：不經過 Cloudflare Access，連埠都沒有用。"""
import base64
import json
import re
import time
import unittest

from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.hashes import SHA256
from support import KEY, Browser, Phone, World

ADMIN = 'https://irl-admin.irl.test'


def b64(b):
    return base64.urlsafe_b64encode(b).decode().rstrip('=')


class Jwt:
    """Cloudflare Access 的替身。"""

    def __init__(self, kid='k1'):
        self.key, self.kid = rsa.generate_private_key(65537, 2048), kid

    def public(self):
        n = self.key.public_key().public_numbers()
        return {'kty': 'RSA', 'kid': self.kid, 'n': b64(n.n.to_bytes(256)), 'e': b64(n.e.to_bytes(3))}

    def sign(self, header=None, **claims):
        t = int(time.time())
        head = b64(json.dumps({'alg': 'RS256', 'kid': self.kid, **(header or {})}).encode())
        body = b64(json.dumps({'iss': 'https://team.cloudflareaccess.com', 'aud': ['aud-1'], 'email': 'Owner@example.com', 'iat': t, 'nbf': t, 'exp': t + 600, **claims}).encode())
        return f'{head}.{body}.' + b64(self.key.sign(f'{head}.{body}'.encode(), padding.PKCS1v15(), SHA256()))


class Gate(World):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.jwt = Jwt()
        self.keys.append(self.jwt.public())
        self.owner = Browser(self, origin=ADMIN, port=self.admin_port)

    async def ask(self, token, path='/api/state'):
        return (await self.owner.get(path, **({'Cf_Access_Jwt_Assertion': token} if token is not None else {})))[0]

    async def test_3_only_with_a_good_token(self):
        self.assertEqual(await self.ask(self.jwt.sign()), 200)
        good, t = self.jwt.sign(), int(time.time())
        bad = {
            '沒有': None, '空的': '', '亂寫': 'a.b.c', '換掉簽章': good[:-8] + 'AAAAAAAA', '別人的金鑰': Jwt().sign(),
            '別的應用程式': self.jwt.sign(aud=['aud-2']), '別的團隊': self.jwt.sign(iss='https://evil.cloudflareaccess.com'),
            '過期': self.jwt.sign(exp=t - 60), '還沒生效': self.jwt.sign(nbf=t + 600), '別的 email': self.jwt.sign(email='eve@example.com'),
            '沒有 email': self.jwt.sign(email=None), '不簽': self.jwt.sign({'alg': 'none'}), '別的演算法': self.jwt.sign({'alg': 'HS256'}),
            '沒有期限': self.jwt.sign(exp=None)}
        for name, token in bad.items():
            for path in '/api/state', '/', '/s/x.js':
                self.assertEqual(await self.ask(token, path), 403, name)

    async def test_people_see_words_not_codes(self):
        page = {'Accept': 'text/html,*/*;q=0.8'}
        good = {**page, 'Cf_Access_Jwt_Assertion': self.jwt.sign()}
        for path, h, status, title, act, to in (
            ('/', page, 403, '這個帳號不能使用管理頁', '換帳號登入', '/cdn-cgi/access/logout'),
            ('/', {**page, 'Cf_Access_Jwt_Assertion': self.jwt.sign(email='eve@example.com')}, 403, '這個帳號不能使用管理頁', '換帳號登入', '/cdn-cgi/access/logout'),
            ('/nope', good, 404, '找不到這個頁面', '回到管理頁', '/'), ('/api/nope', good, 404, '找不到這個頁面', '回到管理頁', '/'),
        ):
            got, text = await self.owner.get(path, **h)
            self.assertEqual(got, status, path)
            for part in f'<h2>{title}</h2>', f'<a class="btn main" href="{to}">{act}</a>', '<h1>中繼站管理</h1>':
                self.assertIn(part, text, path)
            self.assertNotIn('{', re.sub('<style>.*</style>', '', text, flags=re.S), path)
        self.access.ready = False
        self.assertIn('管理頁暫時出了問題', (await self.owner.get('/', **good))[1])
        self.assertEqual(await self.owner.get('/api/state'), (503, {'error': 'noaccess'}))

    async def test_key_rotation(self):
        self.assertEqual(await self.ask(self.jwt.sign()), 200)
        new = Jwt('k2')
        self.keys[:] = [new.public()]
        self.assertEqual(await self.ask(new.sign()), 403)                # 一分鐘內不重抓
        self.access._at -= 61
        self.assertEqual(await self.ask(new.sign()), 200)

    async def test_not_configured_means_closed(self):
        self.access.ready = False
        self.assertEqual(await self.ask(self.jwt.sign()), 503)

    async def test_writes_need_the_right_origin(self):
        h = {'Cf_Access_Jwt_Assertion': self.jwt.sign()}
        self.assertEqual((await self.owner.post('/api/invite', h, nick='amy'))[0], 200)
        for origin in 'https://live.irl.test', 'https://evil.test', None:
            self.assertEqual((await self.owner.post('/api/invite', {**h, 'Origin': origin}, nick='bob'))[0], 403)
        self.assertEqual((await self.owner.post('/api/invite', nick='bob'))[0], 403)


class What(World):
    async def test_admin_sees_no_private_things(self):
        f = await self.user()
        Phone(self, f)
        await self.seconds(8)
        admin = Browser(self, port=self.ctl_port)
        status, r = await admin.get('/api/state')
        x = r['users'][0]
        self.assertEqual((x['nick'], x['on'], x['phone'], x['drops'], x['node'], r['nodes'][0]['id']), ('amy', True, True, 0, 'hk1', 'hk1'))
        n = r['nodes'][0]                        # 線路和上限都是單向的，手機送 5 Mbps 進來就是 5，不是加上送出去的 10
        self.assertEqual((n['mbps'], n['line_mbps'], n['cap_mbps']), (5.0, 100, 42))
        self.assertRegex(r['version'], r'^\d+\.\d+\.\d+$')
        text = json.dumps(r)
        for secret in f.code, f.device, KEY[-4:], 'passphrase', 'settings':
            self.assertNotIn(secret, text)

    async def test_bad_values(self):
        f = await self.user()
        for path, data in ('quota', {'gb': 0}), ('quota', {'gb': True}), ('quota', {'gb': '300'}), ('quota', {'gb': 5001}):
            self.assertEqual((await self.admin(path, who=f.uid, **data))[1]['error'], 'value', data)
        self.assertEqual((await self.admin('quota', who=f.uid, gb=5000))[0], 200)
        for who in None, 'x', 99, True, [1]:
            self.assertEqual((await self.admin('disable', who=who))[0], 404, who)
        self.assertEqual((await self.admin('invite', nick=''))[1]['error'], 'text')
        self.assertEqual((await self.admin('invite', nick='x', region='mars'))[1]['error'], 'region')

    async def test_audit_has_no_full_address(self):
        f = await self.user()
        await f.post('/api/login', login='amy', password='correct horse battery')
        nets = [r['net'] for r in self.store.core.all("SELECT net FROM audit_log WHERE action='login'")]
        self.assertTrue(nets and all(n == '127.0.0.0/24' for n in nets), nets)

    async def test_only_the_tunnel_may_tell_the_address(self):
        f = await self.user()
        h = {'CF_Connecting_IP': '203.0.113.77', 'CF_IPCountry': 'TW', 'X_Forwarded_For': '203.0.113.78'}
        net = lambda: self.store.core.val("SELECT net FROM audit_log WHERE action='login' ORDER BY id DESC")  # noqa: E731
        await f.post('/api/login', h, login='amy', password='correct horse battery')
        self.assertEqual(net(), '127.0.0.0/24')
        self.proxies.tunnel = {'127.0.0.1'}
        await f.post('/api/login', h, login='amy', password='correct horse battery')
        self.assertEqual(net(), 'TW 203.0.113.0/24')
        self.proxies.tunnel, self.proxies.caddy = set(), {'127.0.0.1'}
        await f.post('/api/login', h, login='amy', password='correct horse battery')
        self.assertEqual(net(), '203.0.113.0/24')


if __name__ == '__main__':
    unittest.main()

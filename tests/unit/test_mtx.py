"""設定檔：每一種狀態都用真的 MediaMTX 檢查過，才算對。"""
import asyncio
import os
import unittest
from unittest import mock

import aiohttp
from aiohttp import web

from support import KEY, Phone, World, mtx
from relay.conf import Conf
from relay.crypt import digest, mtx_hash
from relay.mtx import Api, NotApplied, render, validate


class Config(World):
    async def test_every_state_is_valid(self):
        f = await self.user()
        self.accounts.new_computer(f.uid, 'PC', back=True)
        for change in ({'air': 'on'}, {'air': 'on', 'away': 1}, {'air': 'trial'}, {'mode': 'obs'}, {'card': 'portrait'}, {'mode': 'via'},
                       {'mode': 'via', 'air': 'on'}, {'mode': 'via', 'air': 'on', 'away': 1}, {'mode': 'via', 'air': 'trial'}, {'solo': 2, 'air': 'on'}, {'mode': 'via', 'shut': 1}):
            self.engine.set(f.uid, **{'air': 'off', 'away': 0, 'mode': 'relay', 'card': 'landscape', 'solo': 0, 'shut': 0, **change})
            try:
                await self.applier.apply()                               # 裡面會跑 mediamtx --validate-conf
            except NotApplied:
                self.fail(f'{change}：{self.logged[-1]}')
            self.assertEqual('forward' in self.config(), change.get('air', 'off') != 'off', change)
            if change.get('air') == 'on':
                self.assertIn(f'- dest: "rtmp://out:1935/app#{KEY}"', self.config())            # 先到 out 那個容器，下播才會正式結束

    async def test_only_own_permissions(self):
        a, b = await self.user('amy'), await self.user('bob', key='live_bobbobbobbob')
        users = {}
        for block in self.config().split('  - user: ')[1:]:
            name, rest = block.split('\n', 1)
            users[name] = rest.split('paths:')[0]
        mine = users[mtx_hash(digest(a.device))]
        self.assertIn(mtx_hash(digest(a.secret)), mine)
        self.assertIn(f'{{action: publish, path: live/{a.code}}}', mine)
        self.assertNotIn(b.code, mine)
        self.assertEqual(sum('action: api' in u for u in users.values()), 1)
        for u in users.values():
            self.assertTrue('path:' in u or 'action: api' in u, '每個帳號都要限定路徑')

    async def test_plain_codes_are_not_in_the_file(self):
        f = await self.user()
        self.assertNotIn(f.secret, self.config())
        self.assertEqual(os.stat(self.conf.mtx / 'mediamtx.yml').st_mode & 0o777, 0o600)

    async def test_disabled_user_disappears(self):
        f = await self.user()
        self.assertIn(f.code, self.config())
        await self.admin('disable', who=f.uid)
        self.assertNotIn(f.code, self.config())

    async def test_unsafe_value_is_refused(self):
        f = await self.user()
        self.engine.set(f.uid, code='x: {y}\n')
        with self.assertRaises(ValueError):
            render(self.conf, self.store, self.vault, 1)

    async def test_broken_file_never_replaces_the_good_one(self):
        f = await self.user()
        good = self.config()
        real = mtx.render
        mtx.render = lambda *a: real(*a) + '  broken: {nope: 1}\n'
        try:
            with self.assertRaises(NotApplied):
                await self.applier.apply()
        finally:
            mtx.render = real
        self.assertEqual(self.config(), good)
        self.assertFalse([x for x in self.logged if f.code in x or KEY in x])
        for _ in range(100):                                             # 修好之後，背景會自己補上
            if self.config() != good:
                break
            await asyncio.sleep(.05)
        self.assertNotEqual(self.config(), good)

    async def test_error_text_has_no_secret(self):
        p = self.conf.mtx / 'x.yml'
        p.write_text(f'paths:\n  a:\n    srtPublishPassphrase: {"s3cr3t" * 20}\n')
        with self.assertRaises(NotApplied) as e:
            await validate(p)
        self.assertNotIn('s3cr3ts3cr3t', str(e.exception))

    async def test_two_revokes_at_once(self):
        f = await self.user()
        second = (await f.post('/api/me/device', label='第二支'))[1]['name']
        both = [mtx_hash(digest(n)) for n in (f.device, second)]
        self.assertTrue(all(h in self.config() for h in both))
        r = await asyncio.gather(f.post('/api/me/revoke', name=f.device), f.post('/api/me/revoke', name=second))
        self.assertEqual([s for s, _ in r], [200, 200])
        self.assertFalse(any(h in self.config() for h in both))

    async def test_not_applied_is_not_reported_as_done(self):
        f = await self.user()
        self.api.up = False
        self.applier._seen = lambda ver: asyncio.sleep(0, False)
        status, r = await f.post('/api/me/revoke', name=f.device)
        self.assertEqual((status, r['error']), (503, 'notlive'))

    async def test_revoked_but_applied_later(self):
        """作廢的時候，新的設定檔沒有換上去：碼已經不能用了，正在用的那條連線卻還在。換好之後要踢掉它。"""
        f = await self.user()
        phone = Phone(self, f)
        await self.seconds(8)
        kicked = lambda: [c.id for c in self.api.kicked]  # noqa: E731
        self.applier._seen = lambda ver: asyncio.sleep(0, False)
        self.assertEqual((await f.post('/api/me/revoke', name=f.device))[1]['error'], 'notlive')
        await asyncio.sleep(.2)                                          # 試了好幾次都還沒換上去：先不踢，它會用舊的碼連回來
        self.assertNotIn(phone.id, kicked())
        del self.applier._seen
        await self.until(lambda: phone.id in kicked())
        await f.me()
        self.assertEqual((await f.get('/api/me/state'))[1]['events'][0]['kind'], 'revoke')

    async def test_start_that_fails_ends_off_air(self):
        f = await self.user()
        Phone(self, f)
        self.engine.set(f.uid, auto=0)
        await self.seconds(6)
        self.applier._seen = lambda ver: asyncio.sleep(0, False)
        self.assertEqual((await f.post('/api/me/live', do='start'))[0], 503)
        self.assertEqual(self.channel(f)['air'], 'off')


class Networks(unittest.IsolatedAsyncioTestCase):
    """聚合的手機用了幾個網路。數字從 bond 來，連線從 MediaMTX 來，用位址對起來。"""

    async def asyncSetUp(self):
        self.nets, self.asked = {'172.31.77.6:41000': [3100, 1900]}, []
        self.items = [{'id': i, 'state': 'publish', 'path': f'live/{i}', 'remoteAddr': a} for i, a in (('a', '198.51.100.9:5000'), ('b', '172.31.77.6:41000'), ('c', '172.31.77.6:41001'))]
        app = web.Application()
        app.add_routes([web.get('/v3/srt/conns/list', self.conns), web.get('/', self.bond), web.get('/roam', self.roam)])
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        self.addAsyncCleanup(self.runner.cleanup)
        site = web.TCPSite(self.runner, '127.0.0.1', 0)
        await site.start()
        at = 'http://127.0.0.1:%d' % self.runner.addresses[0][1]
        self.api = Api(Conf(mtx_api=at, bond_api=at, roam_api=at + '/roam'), mock.Mock(derive=lambda name: 'api-password'))
        self.addAsyncCleanup(self.api.close)

    async def conns(self, request):
        self.asked.append(request.headers.get('Authorization'))
        most = int(request.query.get('itemsPerPage', 100))               # 跟真的一樣：沒有說要幾條，就只給前 100 條
        return web.json_response({'itemCount': len(self.items), 'pageCount': -(-len(self.items) // most), 'items': self.items[:most]})

    async def bond(self, request):
        self.asked.append(request.headers.get('Authorization'))
        if self.nets is None:
            raise web.HTTPServiceUnavailable
        return web.json_response({'me': '172.31.77.6', 'nets': self.nets})

    async def roam(self, request):
        self.asked.append(request.headers.get('Authorization'))
        if self.nets is None:
            raise web.HTTPServiceUnavailable
        return web.json_response({'me': '172.31.77.7', 'moves': {'172.31.77.6:41001': 7}})

    async def test_connections_that_moved(self):
        """roam 接著的連線，中間換過幾次連接埠。它沒有回應的話，只是不知道，直播照常。"""
        self.assertEqual([c.moves for c in await self.api.conns()], [0, 0, 0])
        await self.api.roamed()
        self.assertEqual([c.moves for c in await self.api.conns()], [0, 0, 7])
        self.nets = None
        with self.assertRaises(aiohttp.ClientError):
            await self.api.roamed()
        self.assertEqual(len(await self.api.conns()), 3)

    async def test_matched_by_address(self):
        self.assertEqual(([c.nets for c in await self.api.conns()], self.api.bond), ([None, None, None], ''))       # bond 還沒回答：照常，只是不知道
        await self.api.bonded()
        self.assertEqual(self.api.bond, '172.31.77.6')                   # 從這裡來的，就是聚合的手機
        self.assertEqual([c.nets for c in await self.api.conns()], [None, [3100, 1900], None])
        self.nets = {}
        await self.api.bonded()
        self.assertEqual([c.nets for c in await self.api.conns()], [None, None, None])
        self.nets = None
        with self.assertRaises(aiohttp.ClientError):
            await self.api.bonded()
        self.assertEqual(len(await self.api.conns()), 3)

    async def test_more_than_a_hundred_connections(self):
        """有人一直來敲門的時候，最後才連上的那支手機也要看得到。"""
        self.items = [{'id': f'knock-{i}', 'state': 'idle', 'remoteAddr': f'198.51.100.7:{i + 1024}'} for i in range(150)] + self.items
        self.assertEqual([c.id for c in await self.api.conns() if c.state == 'publish'], ['a', 'b', 'c'])

    async def test_the_password_goes_to_mediamtx_only(self):
        await self.api.conns()
        await self.api.bonded()
        await self.api.roamed()
        self.assertTrue(self.asked[0].startswith('Basic '))
        self.assertEqual(self.asked[1:], [None, None])


if __name__ == '__main__':
    unittest.main()

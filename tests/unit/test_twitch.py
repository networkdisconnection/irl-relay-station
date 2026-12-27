"""追隨通知：連接 Twitch 帳號、換權杖、聽有沒有人追隨。Twitch 是替身，回答的樣子照它的說明文件。"""
import asyncio
import dataclasses
import json
import unittest

from support import FakeTwitch, World, mock
from relay.twitch import Gone


class Follow(World):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.fake = FakeTwitch()
        at = f'127.0.0.1:{await self._listen(self.fake.app())}'
        self.twitch = self.extras.twitch
        self.addAsyncCleanup(self.twitch.close)                          # 要比替身先關
        self.extras.weather.at = lambda lat, lon: None                   # 不去查天氣：測試裡沒有網路，每次都要等好幾秒
        self.twitch.conf = dataclasses.replace(self.conf, **self.fake.conf(at))
        self.twitch.PACE, self.twitch.SLACK = .02, .5
        for name, value in ('now', lambda: int(self.clock)),:
            p = mock.patch(f'relay.twitch.{name}', value)
            p.start()
            self.addCleanup(p.stop)

    async def state(self, f):
        return (await f.get('/api/me/features'))[1]['follow']

    async def connected(self):
        """一位連接好的使用者，開著網頁。回傳 (他, 他的網頁)。"""
        f = await self.user()
        self.fake.agreed = True
        self.assertEqual((await f.post('/api/me/follow', do='start'))[0], 200)
        await self.until(lambda: not self.twitch._asking)
        ws, _ = await f.ws()
        return f, ws

    async def listening(self):
        f, ws = await self.connected()
        self.twitch.tick()
        await self.until(lambda: self.fake.subs)
        return f, ws

    async def lines(self, ws, n):
        got = []
        while len(got) < n:
            m = await ws.receive_json(timeout=5)
            got += m['lines'] if m['t'] == 'chat' else []
        return [(x['kind'], x['who']) for x in got]

    async def test_without_a_client_id(self):
        f = await self.user()
        self.twitch.conf = self.conf
        self.assertIsNone(await self.state(f))                           # 畫面上照舊說明，沒有連接的按鈕
        self.assertEqual((await f.post('/api/me/follow', do='start'))[1]['error'], 'notwitch')
        self.twitch.tick()
        await self.twitch.renew()
        self.assertEqual(self.fake.calls, [])

    async def test_connect(self):
        f = await self.user()
        self.assertEqual(await self.state(f), {'state': 'off', 'login': None})
        status, s = await f.post('/api/me/follow', do='start')
        self.assertEqual((status, s), (200, {'state': 'asking', 'url': 'https://www.twitch.tv/activate?public=true&device-code=ABCDEFGH', 'code': 'ABCDEFGH'}))
        await self.until(lambda: len(self.fake.calls) > 3)               # 還沒按同意，隔一下再問
        self.assertEqual((await self.state(f))['state'], 'asking')
        self.fake.agreed = True
        await self.until(lambda: not self.twitch._asking)
        self.assertEqual(await self.state(f), {'state': 'on', 'login': 'amy_tw'})
        self.assertEqual((await f.me())['settings']['twitch'], 'amy_tw')         # 聊天室要讀的頻道，順便填好
        saved = json.dumps(self.store.setting(f.uid, 'follow'))
        seen = ' '.join(text for _, text in f.seen) + ' '.join(self.logged) + saved
        self.assertNotIn('secret', seen)                                 # 權杖不能出現在網頁收到的東西、log，也不能沒加密就存起來
        self.assertEqual(self.vault.open(self.store.setting(f.uid, 'follow')['token'], f'{f.uid}:follow'), self.fake.refresh)

    async def test_channel_name_is_kept(self):
        f = await self.user()
        await f.post('/api/me/settings', twitch='other_name')
        self.fake.agreed = True
        await f.post('/api/me/follow', do='start')
        await self.until(lambda: not self.twitch._asking)
        self.assertEqual((await f.me())['settings']['twitch'], 'other_name')

    async def test_refused(self):
        f = await self.user()
        self.fake.agreed = False
        await f.post('/api/me/follow', do='start')
        await self.until(lambda: not self.twitch._asking)
        self.assertEqual((await self.state(f))['state'], 'off')
        self.assertEqual((await f.post('/api/me/follow', do='x'))[1]['error'], 'value')

    async def test_twitch_is_down(self):
        f = await self.user()
        self.fake.up = False
        self.assertEqual(await f.post('/api/me/follow', do='start'), (503, {'error': 'notwitch'}))
        self.assertEqual((await self.state(f))['state'], 'off')

    async def test_someone_follows(self):
        f, ws = await self.listening()
        await f.post('/api/me/feature', name='alert', on=True)
        self.assertEqual(self.fake.subs, [{'type': 'channel.follow', 'version': '2', 'condition': {'broadcaster_user_id': '4242', 'moderator_user_id': '4242'},
                                           'transport': {'method': 'websocket', 'session_id': 's1'}}])
        for who, name in ('1', 'Bob'), ('2', '小葵\n'), ('1', 'Bob'), ('3', 'Eve'):        # 同一個人取消再追隨，不會再說一次
            await self.fake.follow(self.fake.sockets[0], who, name)
        self.assertEqual(await self.lines(ws, 3), [('follow', 'Bob'), ('follow', '小葵'), ('follow', 'Eve')])
        one = next(i['data'] for i in self.extras.overlay.picture(f.uid)['items'] if i['name'] == 'alert')
        self.assertEqual((one['kind'], one['who']), ('follow', 'Bob'))
        self.assertEqual(self.fake.said, [])

    async def test_bots_do_not_push_out_a_subscription(self):
        f, ws = await self.listening()
        for i in range(300):
            self.extras.chat.followed(f.uid, f'bot{i}')
        self.extras.chat.show(f.uid, {'kind': 'sub', 'who': 'Bob', 'n': 1})
        kinds = [x['kind'] for x in self.extras.chat._shown[f.uid]]
        self.assertEqual((kinds[-1], len(kinds)), ('sub', 4))

    async def test_twitch_moves_us(self):
        f, ws = await self.listening()
        old = self.fake.sockets[0]
        await self.fake.tell(old, 'session_reconnect', session={'id': 's1', 'status': 'reconnecting', 'keepalive_timeout_seconds': None, 'reconnect_url': self.twitch.conf.twitch_events + '?x=1'})
        await self.until(lambda: old.closed and len(self.fake.sockets) == 2)
        await asyncio.sleep(.05)
        await self.fake.follow(self.fake.sockets[1], '9', 'Zoe')
        self.assertEqual(await self.lines(ws, 1), [('follow', 'Zoe')])
        self.assertEqual(len(self.fake.subs), 1)                         # 訂閱會跟著過去，不用再訂一次

    async def test_quiet_line_is_replaced(self):
        await self.listening()
        real = asyncio.sleep
        with mock.patch('relay.twitch.asyncio.sleep', lambda s: real(min(s, .02))):
            await self.until(lambda: len(self.fake.sockets) > 1)         # 說好每秒會有消息，過了 1.5 秒都沒有：重連，再訂一次
        await self.until(lambda: len(self.fake.subs) > 1)

    async def test_waiting_starts_over_after_a_long_talk(self):
        """一直連不上才越等越久。聽了很久才斷的，每一次都馬上再連，不然播得越久，沒有通知的時間就越長。"""
        lasted, waits, clock = [3600] * 3 + [0] * 7 + [3600, 0], [], [0.0]

        async def listen(uid):
            if not lasted:
                raise Gone
            clock[0] += lasted.pop(0)
            raise ConnectionError

        async def sleep(seconds):
            waits.append(seconds)
            self.assertLess(len(waits), 50)
        with mock.patch.object(self.twitch, '_listen', listen), mock.patch('relay.twitch.mono', lambda: clock[0]), mock.patch('relay.twitch.asyncio.sleep', sleep):
            await self.twitch._watch(1)
        self.assertEqual(waits, [5, 5, 5, 10, 20, 40, 80, 160, 300, 300, 5, 10])

    async def test_expired_token_is_exchanged(self):
        f, ws = await self.connected()
        before = self.fake.refresh
        self.fake.good.clear()                                           # Twitch 說手上這把不能用了
        self.twitch.tick()
        await self.until(lambda: self.fake.subs)
        self.assertNotEqual(self.fake.refresh, before)
        self.assertEqual(self.vault.open(self.store.setting(f.uid, 'follow')['token'], f'{f.uid}:follow'), self.fake.refresh)
        self.assertEqual((await self.state(f))['state'], 'on')

    async def test_checked_every_hour(self):
        f, ws = await self.listening()
        self.fake.calls.clear()
        self.fake.good.clear()
        with mock.patch('relay.twitch.HOUR', 0):
            await self.fake.tell(self.fake.sockets[0], 'session_keepalive')
            await self.until(lambda: any(name == 'token' for name, _ in self.fake.calls))
        self.assertEqual(self.fake.calls[0][0], 'validate')
        self.assertFalse(self.fake.sockets[0].closed)

    async def test_taken_back_on_twitch(self):
        f, ws = await self.listening()
        await self.fake.tell(self.fake.sockets[0], 'revocation', subscription={'type': 'channel.follow', 'status': 'authorization_revoked'})
        await self.until(lambda: not self.twitch._watching)
        self.assertEqual(await self.state(f), {'state': 'again', 'login': 'amy_tw'})
        self.twitch.tick()
        self.assertFalse(self.twitch._watching)                          # 沒有授權了，不要一直試

    async def test_refresh_token_is_dead(self):
        f, ws = await self.connected()
        self.fake.good.clear()
        self.fake.refresh = 'something else'
        self.twitch.tick()
        await self.until(lambda: not self.twitch._watching)
        self.assertEqual((await self.state(f))['state'], 'again')
        self.assertEqual((await f.post('/api/me/follow', do='start'))[1]['state'], 'asking')
        await self.until(lambda: not self.twitch._asking)
        self.assertEqual((await self.state(f))['state'], 'on')

    async def test_two_at_once_use_the_refresh_token_once(self):
        f, ws = await self.connected()
        self.twitch._access.clear()
        got = await asyncio.gather(*(self.twitch._token(f.uid) for _ in range(5)))
        self.assertEqual((len(set(got)), self.fake.n, (await self.state(f))['state']), (1, 2, 'on'))

    async def test_cancelled_in_the_middle_still_saves(self):
        f, ws = await self.connected()
        self.twitch._access.clear()
        task = asyncio.ensure_future(self.twitch._token(f.uid))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        task.cancel()
        await self.until(lambda: self.fake.n == 2 and not self.twitch._busy)
        self.assertEqual(self.vault.open(self.store.setting(f.uid, 'follow')['token'], f'{f.uid}:follow'), self.fake.refresh)

    async def test_kept_alive_without_a_show(self):
        f, ws = await self.connected()
        n = self.fake.n
        self.clock += 6 * 86400
        await self.twitch.renew()
        self.assertEqual(self.fake.n, n)
        self.clock += 2 * 86400
        await self.twitch.renew()
        self.assertEqual(self.fake.n, n + 1)
        self.fake.up = False                                             # 剛好 Twitch 掛了：下一個小時再試，授權不會不見
        self.clock += 8 * 86400
        await self.twitch.renew()
        self.assertEqual((await self.state(f))['state'], 'on')

    async def test_only_when_someone_needs_it(self):
        f, ws = await self.connected()
        await ws.close()
        await self.until(lambda: not self.engine.listeners.get(f.uid))
        self.twitch.tick()
        self.assertFalse(self.twitch._watching)
        self.engine.set(f.uid, air='on')
        self.twitch.tick()
        await self.until(lambda: self.fake.subs)
        self.engine.set(f.uid, air='off')
        for _ in range(119):
            self.twitch.tick()
        self.assertTrue(self.twitch._watching)
        self.twitch.tick()
        self.assertFalse(self.twitch._watching)
        await self.until(lambda: self.fake.sockets[0].closed)

    async def test_disconnect(self):
        f, ws = await self.listening()
        s = (await f.post('/api/me/follow', do='stop'))[1]
        self.assertEqual(s, {'state': 'off', 'login': None})
        self.assertEqual((self.fake.calls[-1][0], self.fake.good), ('revoke', set()))
        self.assertIsNone(self.store.setting(f.uid, 'follow'))
        await self.until(lambda: self.fake.sockets[0].closed)

    async def test_disabled_account(self):
        f, ws = await self.listening()
        await self.admin('disable', who=f.uid)
        await self.until(lambda: self.fake.sockets[0].closed)
        self.twitch.tick()
        self.assertFalse(self.twitch._watching)
        self.assertEqual((await self.admin('delete', who=f.uid))[0], 200)

    async def test_nobody_else_gets_it(self):
        f, ws = await self.listening()
        other = await self.user('bob')
        theirs, _ = await other.ws()
        await self.fake.follow(self.fake.sockets[0], '1', 'Bob')
        await self.lines(ws, 1)
        self.assertEqual((await self.state(other)), {'state': 'off', 'login': None})
        self.assertFalse(self.extras.chat._shown.get(other.uid))
        with self.assertRaises(TimeoutError):
            while (await theirs.receive_json(timeout=.2))['t'] != 'chat':
                pass


if __name__ == '__main__':
    unittest.main()

"""電腦打不開 Twitch 的走法：手機 → 中繼站 → 電腦的 OBS → 中繼站 → Twitch。"""
import asyncio
import sqlite3
import unittest

from support import GOOD, KEY, Browser, Phone, World, mock, mtx_hash
from relay import store
from relay.crypt import digest
from relay.store import Store


class Via(World):
    async def ready(self, level=5, tried=True, **k):
        """手機在推，OBS 的控制頁連著，還沒開始串流。"""
        f = await self.user(tried=False)
        o = await self.computer(f, level, via=True)
        if tried:
            self.engine.set(f.uid, tried=2)
        phone = Phone(self, f, **k)
        await self.seconds(10)
        return f, o, phone

    async def state(self, f):
        return (await f.get('/api/me/state'))[1]

    async def press(self, f, what, seconds=12):
        """在網頁上按一個按鈕。它在等 OBS 的時候，時間照走。"""
        task = asyncio.ensure_future(f.post('/api/me/live', do=what))
        for _ in range(seconds):
            await asyncio.sleep(.03)
            if task.done():
                break
            await self.seconds(1)
        status, r = await task
        return r

    async def on_air(self, **k):
        f, o, phone = await self.ready(**k)
        s = await self.press(f, 'start')
        self.assertEqual((s.get('state'), s.get('air'), o.streaming, o.scene), ('ok', 'on', True, '實況'), s)
        return f, o, phone

    # ── 加電腦 ──

    async def test_setup(self):
        f = await self.user()
        before = self.path_config(f'live/{f.code}')
        o = await self.computer(f, via=True)
        s, ch = o.setup, self.channel(f)
        self.assertEqual((ch['mode'], (await f.me())['mode'], (await self.state(f))['pc']), ('via', 'via', True))
        self.assertTrue(s['push'].startswith(f"srt://{f.code}.in.irl.test:8891?streamid=publish:prog/{f.code}:"), s['push'])
        self.assertTrue(s['push'].endswith('&latency=2000000') and s['pull'].endswith('&latency=2000000'))
        name, secret = s['push'].split(':')[4:6]
        users = {b.split('\n', 1)[0]: b for b in self.config().split('  - user: ')[1:]}
        mine = users[mtx_hash(digest(name))]
        self.assertIn(mtx_hash(digest(secret.split('&')[0])), mine)
        self.assertIn(f'permissions: [{{action: publish, path: prog/{f.code}}}]', mine)            # 只能送到 prog，不能冒充手機
        self.assertIn(f'[{{action: read, path: live/{f.code}}}, {{action: read, path: prog/{f.code}}}]', self.config())        # 容器自己的程式，兩邊都讀得到
        self.assertIn(f'# on b-{f.code}', self.config())
        self.assertEqual(self.path_config(f'live/{f.code}'), before)      # 有一個字不同，正在推的手機就會被斷開
        for secret in s['push'], name:
            self.assertNotIn(secret, self.config())
        self.assertEqual([k['kind'] for k in (await f.get('/api/me/keys'))[1]['keys']], ['publish', 'read'])       # 手機一支、電腦一台

    async def test_revoke_the_computer(self):
        f, o, _ = await self.on_air()
        await f.post('/api/me/live', do='stop')
        self.assertEqual((await f.post('/api/me/revoke', name=o.setup['name']))[0], 200)
        self.assertNotIn(mtx_hash(digest(o.setup['push'].split(':')[4])), self.config())
        self.assertIn(mtx_hash(digest(f.device)), self.config())
        self.assertFalse((await self.state(f))['pc'])

    async def test_other_ways_have_no_program_path(self):
        f = await self.user()
        o = await self.computer(f, via=True)
        name = mtx_hash(digest(o.setup['push'].split(':')[4]))
        self.assertIn(name, self.config())
        for mode in 'relay', 'obs':
            self.assertEqual((await f.post('/api/me/settings', mode=mode))[0], 200)
            self.assertFalse(name in self.config() or f'prog/{f.code}' in self.config())
            self.assertIn(f'# on w-{f.code}', self.config())
        await f.post('/api/me/settings', mode='via')
        self.assertIn(name, self.config())

    async def test_not_applied_leaves_nothing_behind(self):
        f = await self.user()
        with mock.patch.object(self.applier, '_seen', lambda ver: asyncio.sleep(0, False)):
            self.assertEqual((await f.post('/api/me/obs', via=True))[0], 503)
        self.assertEqual((self.channel(f)['mode'], len(self.accounts.keys(f.uid))), ('relay', 1))
        self.assertEqual(self.store.core.val("SELECT count(*) FROM keys WHERE kind='publish' AND bundle!='' AND revoked_at IS NULL"), 0)

    async def test_a_computer_without_the_way_back(self):
        """以前設定的電腦沒有送回來用的碼：要請他重新設定。"""
        f = await self.user()
        await self.computer(f)
        self.assertEqual((await f.post('/api/me/settings', mode='via'))[0], 200)
        self.assertFalse((await self.state(f))['pc'])

    # ── 一場直播 ──

    async def test_a_whole_show_from_the_phone(self):
        f, o, phone = await self.ready()
        s = await self.state(f)
        self.assertEqual((s['state'], s['air'], s['prog'], s['agent']['streaming']), ('ready', 'off', None, False))
        self.assertNotIn('forward', self.config())
        s = await self.press(f, 'start')
        self.assertEqual((s['state'], s['air'], o.scene, o.streaming), ('ok', 'on', '實況', True), s)
        self.assertIn(f'#{KEY}"', self.path_config(f'out/{f.code}'))      # 由中繼站送 Twitch
        self.assertEqual((s['prog']['kbps'], s['prog']['ok']), (4500, True))

        phone.kbps, phone.rtt = 500, 400.0
        await self.seconds(8)
        self.assertEqual((o.scene, (await self.state(f))['state']), ('低碼率', 'low'))
        phone.kbps = 0
        await self.seconds(5)
        s = await self.state(f)
        self.assertEqual((o.scene, s['state'], s['left']), ('馬上回來', 'lost', None))          # 手機斷線，OBS 還在：不會自動下播
        phone.kbps, phone.rtt = 5000, 40.0
        await self.seconds(15)
        self.assertEqual((o.scene, (await self.state(f))['state']), ('實況', 'ok'))

        self.assertEqual((await self.press(f, 'away'))['state'], 'away')
        self.assertEqual((o.scene, self.channel(f)['away']), ('暫離', 0))
        self.assertEqual((await self.press(f, 'back'))['state'], 'ok')
        s = await self.press(f, 'stop')
        self.assertEqual((s['state'], s['air'], o.streaming), ('ready', 'off', False))
        self.assertNotIn('forward', self.config())
        lives = self.store.user(f.uid).all('SELECT mode,why,rx FROM lives')
        self.assertEqual([(x['mode'], x['why']) for x in lives], [('via', 'me')])
        seconds = self.clock - self.store.user(f.uid).val('SELECT started_at FROM lives')
        self.assertGreater(lives[0]['rx'], 8000 * 125 * (seconds - 30))   # 手機和 OBS 送進來的都要算
        await self.seconds(20)
        self.assertEqual(self.channel(f)['air'], 'off')

    async def test_started_and_stopped_at_the_computer(self):
        f, o, phone = await self.ready()
        o.streaming = True
        await o.report()
        await self.seconds(2)
        self.assertEqual(self.channel(f)['air'], 'off')                  # 畫面還沒接上 out，現在開播會先看到離線卡
        await self.seconds(4)
        s = await self.state(f)
        self.assertEqual((s['air'], s['state'], o.scene), ('on', 'ok', '開場'))      # 開場的場景是人選的，不要動它
        self.assertEqual(s['events'][0]['info'], {'by': 'obs'})
        await o.stops('asked')
        await self.seconds(2)
        s = await self.state(f)
        self.assertEqual((s['air'], s['events'][0]['kind'], s['events'][0]['info']), ('off', 'end', {'by': 'obs'}))
        self.assertNotIn('noprog', [e['kind'] for e in s['events']])

    async def test_never_by_itself_before_the_trial(self):
        f, o, phone = await self.ready(tried=False)
        self.engine.set(f.uid, tried=1)                                  # 手機試播過不算：Twitch 收到的是 OBS 的畫面，那一段還沒試過
        self.assertFalse((await f.me())['tried'])
        o.streaming = True
        await o.report()
        await self.seconds(20)
        self.assertEqual(self.channel(f)['air'], 'off')
        self.assertNotIn('forward', self.config())
        self.assertEqual((await self.press(f, 'start'))['air'], 'on')     # 自己按還是可以

    async def test_trial(self):
        f, o, phone = await self.ready(tried=False)
        self.assertEqual((await self.press(f, 'trial'))['state'], 'trial')
        self.assertIn(f'#{KEY}?bandwidthtest=true"', self.path_config(f'out/{f.code}'))
        self.assertEqual(o.orders, [])                                   # 絕對不能自動叫 OBS 開始：他可能還沒把 Twitch 換掉，一開始就真的播出去了
        self.assertEqual((await self.press(f, 'tried'))['error'], 'noprog')
        o.streaming = True
        await o.report()
        await self.seconds(65)
        s = await self.state(f)
        self.assertEqual((s['state'], s['prog']['line'], s['line']['good']), ('trial', {'secs': 60, 'good': True, 'slow': False, 'kbps': 4500}, True))
        self.assertEqual((await self.press(f, 'tried'))['air'], 'off')
        self.assertEqual((o.streaming, self.channel(f)['tried'], (await f.me())['tried']), (False, 2, True))      # 順便請 OBS 停下來
        await self.seconds(5)
        self.assertEqual((self.channel(f)['air'], self.channel(f)['hold']), ('off', 0))
        o.streaming = True
        await o.report()
        await self.seconds(6)
        self.assertEqual(self.channel(f)['air'], 'on')                   # 之後在 OBS 按開始串流，就會開播

    async def test_a_new_key_needs_a_new_trial(self):
        f, o, phone = await self.ready()
        await f.post('/api/me/target', key='live_1234567890_abc')                 # 假的。gitleaks:allow
        self.assertFalse((await f.me())['tried'])

    async def test_changing_the_way_never_starts_a_show(self):
        f, o, phone = await self.ready()
        self.engine.set(f.uid, tried=3)
        await f.post('/api/me/settings', mode='relay')                   # 手機正在推，而且試播過
        await self.seconds(20)
        self.assertEqual((self.channel(f)['air'], self.channel(f)['hold']), ('off', 1))
        phone.vanish()
        await self.seconds(3)
        phone.connect()
        await self.seconds(8)
        self.assertEqual(self.channel(f)['air'], 'on')                   # 下一次按開始才會

    async def test_the_phone_picture_is_never_shown_first(self):
        f = await self.user()
        phone = Phone(self, f)
        self.engine.set(f.uid, auto=0)
        await self.seconds(6)
        self.assertEqual(self.engine.live(self.channel(f)).writer, f'w-{f.code}')
        await self.computer(f, via=True)
        self.assertIn(f'w-{f.code}', [c.user for c in self.api.kicked])
        self.assertNotIn(phone.id, [c.id for c in self.api.kicked])

    # ── 出狀況 ──

    async def test_obs_loses_the_line(self):
        f, o, phone = await self.on_air()
        o.sends, n = False, len(o.orders)                                # OBS 還在重連，streaming 一直是真的
        await self.seconds(4)
        s = await self.state(f)
        self.assertEqual((s['state'], s['air'], s['events'][0]['kind'], o.orders[n:]), ('noprog', 'on', 'noprog', []))
        await self.seconds(4)                                            # 那條連線真的斷了：馬上叫它先停再開始，不等它自己重連
        self.assertEqual(o.orders[n:], [('stop', None), ('start', None)])
        await self.seconds(56)
        self.assertTrue(3 <= o.orders[n:].count(('start', None)) <= 5, o.orders[n:])         # 說開始了，畫面卻一直沒到：越等越久
        self.assertEqual(self.engine.live(self.channel(f)).points[-1]['mark'], 'card')
        self.assertTrue(535 <= (await self.state(f))['left'] <= 550)
        o.sends = True
        await self.seconds(6)
        s = await self.state(f)
        self.assertEqual((s['state'], s['left']), ('ok', None))
        self.assertEqual([(e['kind'], e['n']) for e in s['events'][:1]], [('noprog', 1)])
        self.assertGreater(s['events'][0]['secs'], 55)

    async def test_a_computer_that_keeps_dropping(self):
        """一直斷線的話，就算現在是通的，網頁也要知道，讓人隨時可以改用手機。每一場、人說電腦好了之後，都從頭算。"""
        f, o, phone = await self.on_air()
        for n in 1, 2, 3:
            o.sends = False
            await self.seconds(8)
            o.sends = True
            await self.seconds(25)
            s = await self.state(f)
            self.assertEqual((s['state'], s['drops']), ('ok', n))
        [mine] = (await Browser(self, port=self.ctl_port).get('/api/state'))[1]['users']
        self.assertEqual((mine['on'], mine['drops']), (True, 3))          # 管理頁也看得到，有人來問的時候才知道
        self.assertEqual((await self.press(f, 'solo'))['drops'], 0)
        apply, seen = self.engine.applier.apply, []

        async def look():
            seen.append(self.engine.view(self.channel(f)['user_id'])['drops'])       # 切換要一點時間，這中間也不能閃一下舊的次數
            await apply()
        self.engine.applier.apply = look
        self.assertEqual((await self.press(f, 'pc'))['drops'], 0)
        self.engine.applier.apply = apply
        self.assertEqual(seen, [0])
        self.engine.live(self.channel(f)).dropped(self.clock)
        self.assertEqual((await self.state(f))['drops'], 1)
        await self.press(f, 'stop')
        await self.seconds(5)
        self.assertEqual((await self.press(f, 'start'))['drops'], 0)

    async def test_stopping_is_not_a_drop(self):
        """看不到控制頁，人在電腦上停止串流：不是斷線。"""
        f, o, phone = await self.on_air()
        await o.ws.close()
        o.dead = True                                                    # 這個替身連手機的畫面也不拉了：這算一次
        await self.seconds(40)
        o.streaming = False
        await self.seconds(20)
        s = await self.state(f)
        self.assertEqual((s['state'], s['air'], s['drops']), ('ending', 'on', 1))

    async def test_a_late_picture_from_obs_is_not_cut(self):
        """電腦那一段再晚也不踢：OBS 斷線之後可能會當掉。也不能因此把人按的停止當成斷線。"""
        f, o, phone = await self.on_air()
        o.rtt = 15000.0
        await self.seconds(30)
        s = await self.state(f)
        self.assertEqual((self.api.kicked, s['state'], [e for e in s['events'] if e['kind'] == 'late']), ([], 'ok', []))
        await o.ws.close()
        o.dead = True
        await self.seconds(2)
        o.streaming = False
        await self.seconds(10)
        self.assertEqual((await self.state(f))['state'], 'ending')

    async def test_a_scene_without_the_phone(self):
        """有的人設定成離開實況的場景，就關掉手機的畫面：按暫離不是斷線。在實況裡停了才是。"""
        f, o, phone = await self.on_air()
        await self.press(f, 'away')
        o.pulls = False
        await self.seconds(8)
        o.pulls = True
        await self.press(f, 'back')
        await self.seconds(12)
        s = await self.state(f)
        self.assertEqual((s['state'], s['drops']), ('ok', 0))
        o.pulls = False
        await self.seconds(8)
        self.assertEqual((await self.state(f))['drops'], 1)

    async def test_say_it_once(self):
        """在聊天室連打兩次 !brb 或 !back，時間軸只記一次。"""
        f, o, phone = await self.on_air()
        for what in 'away', 'away', 'back', 'back':
            await self.engine.do(f.uid, what, 'chat')
        self.assertEqual([e['kind'] for e in (await self.state(f))['events'][:3]], ['back', 'away', 'start'])
        self.assertEqual((o.scene, (await self.state(f))['state']), ('實況', 'ok'))

    async def test_obs_comes_back_by_itself(self):
        """只是頓了一下，連線沒有斷，或是它自己先接回來了：不要去動它。"""
        f, o, phone = await self.on_air()
        o.sends, n = False, len(o.orders)
        await self.seconds(5)
        o.sends = True
        await self.seconds(3)
        await self.engine.do(f.uid, 'again', '')                         # 剛好排在後面的那一個
        await self.seconds(20)
        self.assertEqual((o.orders[n:], (await self.state(f))['state']), ([], 'ok'))

    async def test_the_scene_stays_when_obs_starts_again(self):
        """人在暫離的時候 OBS 斷線：重新開始之後還是暫離，不能露出手機的畫面。"""
        f, o, phone = await self.on_air()
        await self.press(f, 'away')
        o.sends, n = False, len(o.orders)
        await self.seconds(9)
        o.sends = True
        await self.seconds(20)
        self.assertEqual((o.orders[n:], o.scene, (await self.state(f))['state']), ([('stop', None), ('start', None)], '暫離', 'away'))

    async def test_the_whole_computer_loses_the_line(self):
        """控制頁也一起斷線的話，它一連回來就叫 OBS 重新開始：OBS 自己要等很久才會再試一次。"""
        f, o, phone = await self.on_air()
        o.dead, o.sends = True, False
        await o.ws.close()
        await self.seconds(60)
        self.assertEqual((await self.state(f))['air'], 'on')
        again = await self.computer(f, setup=o.setup, streaming=True, sends=False, scene='實況')
        await self.seconds(1)
        self.assertEqual(again.orders, [('stop', None), ('start', None)])
        again.sends = True
        await self.seconds(8)
        s = await self.state(f)
        self.assertEqual((s['state'], s['air'], len(again.orders)), ('ok', 'on', 2))
        self.assertEqual(self.store.user(f.uid).val('SELECT count(*) FROM lives'), 1)

    async def test_the_line_is_lost_without_the_permission(self):
        """沒有准許從網站開播：等 OBS 自己重連，不去動它。"""
        f, o, phone = await self.ready(level=4)
        o.streaming = True
        await o.report()
        await self.seconds(6)
        o.sends, n = False, len(o.orders)
        await self.seconds(60)
        self.assertEqual((o.orders[n:], (await self.state(f))['air'], (await self.state(f))['state']), ([], 'on', 'noprog'))

    async def test_obs_gives_up(self):
        """斷線之後，OBS 有時候不重連，直接就停了。那不是人按的：不能下播，網路好了要自己接得回來。"""
        f, o, phone = await self.on_air()
        o.sends, o.starts, n = False, False, len(o.orders)               # 電腦的網路壞了，叫它重新開始也接不上
        await self.seconds(5)
        await o.stops('broke')
        await self.seconds(60)
        s = await self.state(f)
        self.assertEqual((s['state'], s['air']), ('noprog', 'on'))
        self.assertTrue(530 < s['left'] < 545, s['left'])
        tries = o.orders[n:].count(('start', None))
        self.assertTrue(3 <= tries <= 5, tries)                          # 越等越久，電腦上的錯誤視窗才不會太多
        o.sends = o.starts = True
        await self.seconds(100)
        s = await self.state(f)
        self.assertEqual((s['state'], s['air'], o.streaming, o.scene), ('ok', 'on', True, '實況'))
        self.assertEqual(self.store.user(f.uid).val('SELECT count(*) FROM lives'), 1)
        n, o.starts = len(o.orders), False
        await o.stops('broke')                                           # 好好地播了一陣子又停掉：馬上再叫，也從 5 秒開始等
        await self.seconds(20)
        self.assertEqual(o.orders[n:].count(('start', None)), 3)

    async def test_the_line_is_back(self):
        """只有串流不通。OBS 又拉得到手機的畫面，就知道它的網路好了：馬上叫它重新開始，不用等到下一次。"""
        f, o, phone = await self.on_air()
        o.sends = o.starts = o.pulls = False
        await self.seconds(50)                                           # 叫了好幾次都接不上，下一次要再等半分鐘
        n, o.starts, o.sends = len(o.orders), True, True
        await self.seconds(10)
        self.assertEqual((o.orders[n:], (await self.state(f))['state']), ([], 'noprog'))
        o.pulls = True
        await self.seconds(3)
        self.assertEqual((o.orders[n:], (await self.state(f))['air']), ([('start', None)], 'on'))
        await self.seconds(20)
        self.assertEqual(((await self.state(f))['state'], o.orders[n:]), ('ok', [('start', None), ('scene', '實況')]))      # 拉不到手機畫面的時候，切到了馬上回來

    async def test_obs_gives_up_again_and_again(self):
        """每次都接得上，可是撐不到半分鐘又停：一樣越等越久，不能一直叫。"""
        f, o, phone = await self.on_air()
        n = len(o.orders)
        for _ in range(200):
            if o.streaming:
                await self.seconds(3)
                await o.stops('broke')
            await self.seconds(1)
        tries = o.orders[n:].count(('start', None))
        self.assertTrue(5 <= tries <= 9, tries)
        self.assertEqual((await self.state(f))['air'], 'on')

    async def test_obs_takes_long_to_start_again(self):
        """OBS 自己停了超過 2 分鐘，叫它重新開始，它又連了很久：還在開始，不能當成有人按了停止，也不能再叫一次。"""
        f, o, phone = await self.on_air()
        o.starts = False
        await o.stops('broke')
        await self.seconds(100)
        o.starts, o.slow, n = True, True, len(o.orders)
        await self.seconds(100)
        self.assertEqual((o.orders[n:], o.end, (await self.state(f))['air'], (await self.state(f))['state']), ([('start', None)], 'start', 'on', 'noprog'))
        o.streaming, o.end = True, ''
        await o.report()
        await self.seconds(8)
        self.assertEqual((await self.state(f))['state'], 'ok')

    async def test_obs_gives_up_while_the_page_is_away(self):
        """整台電腦都斷線：控制頁連回來之後，才說 OBS 自己停了。"""
        f, o, phone = await self.on_air()
        o.dead, o.sends = True, False
        await o.ws.close()
        await self.seconds(20)
        o.streaming = False
        again = await self.computer(f, setup=o.setup)
        await again.stops('broke')
        await self.seconds(8)
        s = await self.state(f)
        self.assertEqual((s['state'], s['air'], again.streaming), ('ok', 'on', True))

    async def test_the_page_drops_while_obs_is_down(self):
        """OBS 自己停了超過 2 分鐘，這時候控制頁也斷了一下：不能當成有人按了停止。"""
        f, o, phone = await self.on_air()
        o.starts = False
        await o.stops('broke')                                           # 線路是通的，所以那條連線結束得很乾脆
        await self.seconds(150)
        self.assertEqual(self.engine.live(self.channel(f)).prog.how, 'stop')
        o.dead = True
        await o.ws.close()
        await self.seconds(30)
        s = await self.state(f)
        self.assertEqual((s['state'], s['air']), ('noprog', 'on'))
        self.assertGreater(s['left'], 400)
        ws = await self.door('/ws/agent', o.setup['agent'].split('#')[1])        # 連回來了，還沒說 OBS 現在怎麼樣
        await ws.receive_json(timeout=5)
        await self.seconds(2)
        self.assertEqual((await self.state(f))['air'], 'on')
        again = await self.computer(f, setup=o.setup)
        await again.stops('broke')
        await self.seconds(65)
        s = await self.state(f)
        self.assertEqual((s['state'], s['air'], again.streaming), ('ok', 'on', True))

    async def test_giving_up_and_the_end_at_the_same_time(self):
        """OBS 自己停了，使用者在網站按「結束直播」：不能又把 OBS 叫起來。"""
        f, o, phone = await self.on_air()
        o.sends = o.starts = False
        await self.seconds(5)
        await o.stops('broke')
        await self.seconds(8)
        await self.press(f, 'stop')
        n, o.sends, o.starts = len(o.orders), True, True
        self.engine.spawn(self.engine.do(f.uid, 'again', ''))            # 剛好排在後面的那一個
        await self.seconds(90)
        self.assertEqual(((await self.state(f))['air'], o.streaming, o.orders[n:]), ('off', False, []))

    async def test_giving_up_without_the_permission(self):
        """使用者沒有准許從網站開播：不要一直叫，也不要下播，請人去電腦上按。"""
        f, o, phone = await self.ready(level=4)
        o.streaming = True
        await o.report()
        await self.seconds(6)
        self.assertEqual((await self.state(f))['air'], 'on')
        await o.stops('broke')
        await self.seconds(130)
        s = await self.state(f)
        self.assertEqual((s['air'], s['state'], o.orders.count(('start', None))), ('on', 'ending', 0))
        self.assertGreater(s['left'], 400)

    async def test_stopped_by_hand_while_reconnecting(self):
        """OBS 還在重連的時候，在電腦上按了停止：馬上下播，跟平常一樣。"""
        f, o, phone = await self.on_air()
        o.sends = False
        await self.seconds(20)
        await o.stops('asked')
        await self.seconds(2)
        s = await self.state(f)
        self.assertEqual((s['air'], next(e['info'] for e in s['events'] if e['kind'] == 'end')), ('off', {'by': 'obs'}))

    async def test_stopped_by_hand_while_the_page_is_away(self):
        """整台電腦都斷線的時候，在電腦上按了停止：連回來就下播。"""
        f, o, phone = await self.on_air()
        o.dead, o.sends = True, False
        await o.ws.close()
        await self.seconds(20)
        again = await self.computer(f, setup=o.setup)
        await again.stops('asked')
        await self.seconds(2)
        self.assertEqual(((await self.state(f))['air'], again.orders), ('off', []))

    async def test_own_scenes_without_the_phone(self):
        """只送電腦的畫面，手機沒有連過：不動使用者自己的場景。"""
        f = await self.user(tried=False)
        o = await self.computer(f, via=True, SCENES=['主畫面', '斷線'], scene='主畫面')
        o.mine = {'live': '主畫面', 'brb': '斷線'}
        await f.post('/api/me/scenes', **o.mine)
        self.engine.set(f.uid, tried=2)
        o.streaming = True                                               # 在電腦上按「開始串流」，畫面一到就會自動開播
        await o.report()
        await self.seconds(30)
        s = await self.state(f)
        self.assertEqual((s['state'], s['air'], o.scene, o.orders), ('absent', 'on', '主畫面', []))

    async def test_restart_before_the_line_is_back(self):
        """按了「重新開始串流」，可是電腦的網路還沒好：不能因為這樣就下播。"""
        f, o, phone = await self.on_air()
        o.sends = o.starts = False
        await self.seconds(6)
        self.assertEqual((await self.press(f, 'start'))['error'], 'nostart')
        await self.seconds(10)
        self.assertEqual((await self.state(f))['air'], 'on')
        o.sends = o.starts = True
        await self.seconds(30)
        s = await self.state(f)
        self.assertEqual((s['state'], s['air'], o.streaming), ('ok', 'on', True))

    async def test_restart_and_obs_says_nothing(self):
        """按了「重新開始串流」，OBS 停了，可是沒有再開始，也沒有說為什麼：中繼站自己再叫一次。"""
        f, o, phone = await self.on_air()
        o.sends = False
        await self.seconds(6)
        real, o.ws.send_json = o.ws.send_json, lambda m: real({**m, 'end': 'told'} if m.get('t') == 'obs' and not m['streaming'] else m)
        o.starts = False
        self.assertIn('error', await self.press(f, 'start'))
        o.sends = o.starts = True
        await self.seconds(20)
        s = await self.state(f)
        self.assertEqual((s['state'], s['air'], o.streaming), ('ok', 'on', True))

    async def test_started_by_hand_after_the_site_ended_it(self):
        """在網站結束直播，OBS 跟著停了。之後在電腦上按「開始串流」，照樣會自動開播。"""
        f, o, phone = await self.on_air()
        await self.press(f, 'stop')
        self.assertEqual((o.streaming, o.end), (False, 'told'))
        await self.seconds(5)
        self.assertFalse((await self.state(f))['hold'])
        o.streaming = True
        await o.report()
        await self.seconds(8)
        self.assertEqual((await self.state(f))['air'], 'on')

    async def test_obs_never_comes_back(self):
        f, o, phone = await self.on_air()
        o.sends = False
        await self.seconds(615)
        s = await self.state(f)
        self.assertEqual((s['air'], next(e['info'] for e in s['events'] if e['kind'] == 'end')), ('off', {'by': 'lost'}))
        self.assertFalse(o.streaming)                                    # 請它停下來，不然等一下連上了又自己播出去

    async def test_closed_but_still_streaming(self):
        """連線斷得很乾脆，看起來像按了停止；可是控制頁說 OBS 還在串流，它馬上會自己連回來。"""
        f, o, phone = await self.on_air()
        o.sends, o.rx = False, 0
        await self.seconds(5)
        s = await self.state(f)
        self.assertEqual((s['state'], self.engine.live(self.channel(f)).prog.how), ('noprog', 'stop'))
        self.assertGreater(s['left'], 500)
        await self.seconds(200)
        self.assertEqual((await self.state(f))['air'], 'on')

    async def test_obs_crashes_and_comes_back(self):
        """OBS 當掉再打開：控制頁說沒在串流，但那不是人按的，不能就這樣下播。"""
        f, o, phone = await self.on_air()
        o.dead, o.sends = True, False
        await o.ws.close()
        await self.seconds(20)
        o.streaming = False
        self.assertEqual((await self.state(f))['air'], 'on')
        again = await self.computer(f, setup=o.setup)                    # 重新打開的 OBS，一開始沒有在串流
        await self.seconds(5)
        s = await self.state(f)
        self.assertEqual((s['air'], s['state'], again.streaming), ('on', 'noprog', False))
        s = await self.press(f, 'start')                                 # 在手機上叫它繼續
        self.assertEqual((s['air'], again.streaming), ('on', True), s)
        await self.seconds(5)
        self.assertEqual(((await self.state(f))['state'], again.scene), ('ok', '實況'))
        self.assertEqual(self.store.user(f.uid).val('SELECT count(*) FROM lives'), 1)

    async def test_stopped_without_the_control_page(self):
        f, o, phone = await self.on_air()
        await o.ws.close()
        o.dead = True
        await self.seconds(20)
        self.assertEqual((await self.state(f))['state'], 'ok')           # 畫面還在，就算控制頁不見了，觀眾也沒有影響
        o.streaming = False
        await self.seconds(3)
        s = await self.state(f)
        self.assertEqual(s['state'], 'ending')
        self.assertTrue(110 <= s['left'] <= 120, s['left'])
        await self.seconds(120)
        self.assertEqual((await self.state(f))['air'], 'off')

    async def test_obs_cannot_start(self):
        f, o, phone = await self.ready()
        o.starts = False
        self.assertEqual((await self.press(f, 'start'))['error'], 'nostart')
        self.assertEqual((self.channel(f)['air'], self.config().count('forward')), ('off', 0))

    async def test_obs_is_not_set_up(self):
        """OBS 的串流設定還沒改：它說在串流，這裡卻什麼都沒有收到。它可能直接送到 Twitch 了。"""
        f, o, phone = await self.ready()
        o.sends = False
        r = await self.press(f, 'start')
        self.assertEqual((r['error'], self.channel(f)['air'], o.streaming), ('noprog', 'off', False))
        o.streaming = True
        await o.report()
        await self.seconds(1)
        self.assertEqual((await self.state(f))['state'], 'ready')
        await self.seconds(5)
        self.assertEqual((await self.state(f))['state'], 'astray')

    async def test_wrong_format_from_obs(self):
        f, o, phone = await self.ready()
        self.api.track[o.program] = {'H265': (1920, 1080), 'MPEG-4 Audio': None}
        r = await self.press(f, 'start')
        self.assertEqual((r['error'], self.channel(f)['air'], o.streaming), ('badprog', 'off', False))
        self.api.track[o.program] = GOOD
        await self.press(f, 'start')
        self.assertEqual((await self.state(f))['state'], 'ok')
        self.engine.live(self.channel(f)).prog.tracks = {'AV1': (1920, 1080)}
        self.assertEqual((await self.state(f))['state'], 'badprog')

    async def test_away_works_without_the_control_page(self):
        f, o, phone = await self.on_air()
        await o.ws.close()
        o.dead = True
        await self.seconds(1)
        self.assertEqual((await f.post('/api/me/live', do='away'))[1]['state'], 'away')          # 不用等 OBS，所以時間不走：在寫的那個程式要是被踢掉的，不能是它自己先走了
        self.assertNotIn(f'path: out/{f.code}', self.config())           # 兩個程式都不准寫，觀眾看到離線卡
        self.assertNotIn('# on ', self.config())
        self.assertIn('forward', self.path_config(f'out/{f.code}'))
        self.assertIn(f'b-{f.code}', [c.user for c in self.api.kicked])
        self.assertEqual((await self.state(f))['events'][0]['info'], {'by': 'me', 'card': 'noobs'})          # 觀眾看到的不是 OBS 的「暫離」場景，要說明原因
        self.assertEqual((await self.press(f, 'back'))['air'], 'on')
        self.assertIn(f'# on b-{f.code}', self.config())

    async def test_away_says_why_obs_did_not_switch(self):
        """控制頁連著，但是切不了場景：觀眾一樣看到離線卡，時間軸寫出原因。切得了的話，什麼都不用說。"""
        f, o, phone = await self.on_air()
        for change, card in (lambda: None, {}), (lambda: setattr(o, 'SCENES', [s for s in o.SCENES if s != '暫離']), {'card': 'noscene'}), (lambda: setattr(o, 'level', 3), {'card': 'obslevel'}):
            change()
            await o.report()
            await self.engine.do(f.uid, 'away', 'chat')
            s = await self.state(f)
            self.assertEqual((s['state'], s['events'][0]['kind'], s['events'][0]['info']), ('away', 'away', {'by': 'chat', **card}))
            self.assertEqual((o.scene == '暫離', self.channel(f)['away']), (not card, int(bool(card))))
            if o.level > 3:
                await self.engine.do(f.uid, 'back', 'chat')
                await self.seconds(8)

    async def test_solo_and_back_to_the_computer(self):
        f, o, phone = await self.on_air()
        o.sends = False
        await self.seconds(8)
        live = self.path_config(f'live/{f.code}')
        s = await self.press(f, 'solo')
        self.assertEqual((s['mode'], s['solo'], s['air']), ('relay', 'via', 'on'))
        self.assertIn(f'# on w-{f.code}', self.config())
        self.assertIn(f'prog/{f.code}', self.config())                   # OBS 還可以連回來
        self.assertEqual(self.path_config(f'live/{f.code}'), live)
        self.assertNotIn(phone.id, [c.id for c in self.api.kicked])
        self.assertEqual((await self.press(f, 'pc'))['error'], 'noprog')
        o.sends = True
        await self.seconds(10)
        self.assertTrue(o.streaming)                                     # 送回中繼站的 OBS 不會搶 Twitch，不用叫它停
        s = await self.press(f, 'pc')
        self.assertEqual((s['mode'], s['solo'], s['air'], o.orders[-1]), ('via', None, 'on', ('scene', '實況')))
        await self.seconds(3)
        self.assertEqual((await self.state(f))['state'], 'ok')
        self.assertEqual(self.store.user(f.uid).val('SELECT count(*) FROM lives'), 1)
        self.assertEqual([e['kind'] for e in (await self.state(f))['events'][:4]], ['pc', 'solo', 'noprog', 'start'])

    async def test_back_to_a_computer_that_was_restarted(self):
        """電腦重新開機了：OBS 開著，但是沒有在串流。按一下就好，不需要有人在電腦旁邊。"""
        f, o, phone = await self.on_air()
        o.dead, o.streaming = True, False
        await o.ws.close()
        await self.press(f, 'solo')
        await self.seconds(20)
        self.assertEqual((await self.press(f, 'pc'))['error'], 'noobs')
        again = await self.computer(f, setup=o.setup)
        await self.seconds(5)
        self.assertEqual((again.streaming, self.channel(f)['mode'], self.channel(f)['air']), (False, 'relay', 'on'))
        s = await self.press(f, 'pc')
        self.assertEqual((s['mode'], s['air'], again.streaming), ('via', 'on', True), s)
        await self.seconds(12)
        self.assertEqual(((await self.state(f))['state'], again.scene), ('ok', '實況'))
        self.assertEqual(self.store.user(f.uid).val('SELECT count(*) FROM lives'), 1)

    async def test_the_control_page_waits_for_us(self):
        """連不到網站時，控制頁要不要自己切到「馬上回來」：畫面會送回中繼站的話，不要。"""
        f = await self.user()
        for via, alone in (True, False), (False, True):
            o = await self.computer(f, via=via)
            await self.until(lambda: o.heard and 'alone' in o.heard[-1])
            self.assertEqual(o.heard[-1]['alone'], alone)

    async def test_stop_during_solo_does_not_start_again(self):
        f, o, phone = await self.on_air()
        await self.press(f, 'solo')
        s = await self.press(f, 'stop')
        self.assertEqual((s['mode'], s['solo'], s['air'], o.streaming), ('via', None, 'off', False))
        await self.seconds(30)
        self.assertEqual(self.channel(f)['air'], 'off')

    async def test_without_full_permission(self):
        f, o, phone = await self.ready(level=4)
        self.assertEqual((await self.press(f, 'start'))['error'], 'obslevel')
        self.engine.set(f.uid, auto=0)
        o.streaming = True
        await o.report()
        await self.seconds(10)
        s = await self.press(f, 'start')                                 # 人在電腦上開始了，這裡只要播出去
        self.assertEqual((s['air'], o.scene), ('on', '實況'))
        s = await self.press(f, 'stop')
        self.assertEqual((s['air'], o.streaming), ('off', True))         # 停不了 OBS，但觀眾已經看不到了
        await self.seconds(30)
        self.assertEqual(self.channel(f)['air'], 'off')

    async def test_too_fast(self):
        f, o, phone = await self.ready()
        o.kbps = 15000
        await self.press(f, 'start')
        await self.seconds(75)
        self.assertIn(f'prog/{f.code}', [c.path for c in self.api.kicked])
        self.assertIn(('toofast', {'by': 'obs'}), [(e['kind'], e['info']) for e in (await self.state(f))['events']])

    async def test_pause_everything(self):
        f, o, phone = await self.on_air()
        self.assertEqual((await self.admin('pause', on=True))[0], 200)
        await self.seconds(3)
        self.assertNotIn(f.code, self.config())
        self.assertEqual((self.channel(f)['air'], o.streaming), ('off', False))

    async def test_line_is_shared_by_both(self):
        f, o, phone = await self.on_air()
        node = (await self.admin_state())['nodes'][0]
        self.assertEqual(node['mbps'], 9.5)

    async def admin_state(self):
        from support import Browser
        return (await Browser(self, port=self.ctl_port).get('/api/state'))[1]


class Upgrade(World):
    """v1.2.0 的資料庫打開之後，什麼都要在。"""

    def test_old_database(self):
        root = self.root / 'old'
        root.mkdir()
        with sqlite3.connect(root / 'core.db') as con:
            con.executescript(store.CORE[0] + ';PRAGMA user_version=1;')
            con.execute("INSERT INTO nodes(id,host) VALUES('hk1','hk1.irl.test')")
            for uid, mode, solo in (1, 'relay', 0), (2, 'obs', 0), (3, 'relay', 1):
                con.execute("INSERT INTO users(id,login,nick,state,created_at) VALUES(?,?,?,'active',1)", (uid, f'u{uid}', f'n{uid}'))
                con.execute('INSERT INTO channels(user_id,code,node_id,mode,pub_pass,read_pass,quota_gb,air,air_at,solo,tried,hold,offair_min,card) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                            (uid, f'code{uid}', 'hk1', mode, f'pub{uid}', f'read{uid}', 100 + uid, 'on', 5, solo, 1, 0, 30, 'portrait'))
            before = con.execute('SELECT * FROM channels ORDER BY user_id').fetchall()
        con.close()
        new = Store(root)
        self.addCleanup(new.close)
        self.assertEqual([tuple(r)[:len(before[0])] for r in new.core.all('SELECT * FROM channels ORDER BY user_id')], before)
        self.assertEqual((new.core.val('PRAGMA user_version'), new.core.all('PRAGMA foreign_key_check')), (len(store.CORE), []))
        new.core.run("UPDATE channels SET mode='via', solo=2 WHERE user_id=1")
        new.core.run('DELETE FROM users WHERE id=2')                      # 刪人的時候，頻道還是要跟著刪
        self.assertEqual([r['user_id'] for r in new.core.all('SELECT user_id FROM channels ORDER BY 1')], [1, 3])
        with self.assertRaises(sqlite3.IntegrityError):
            new.core.run("UPDATE channels SET mode='x'")
        with sqlite3.connect(root / f'core.db.before-v{len(store.CORE)}') as con:          # 要退回舊版時用這一份
            self.assertEqual((con.execute('PRAGMA user_version').fetchone()[0], con.execute('SELECT * FROM channels ORDER BY user_id').fetchall()), (1, before))
        con.close()


if __name__ == '__main__':
    unittest.main()

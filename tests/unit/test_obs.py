"""有電腦的走法：控制頁、自動切場景、改成只用手機播。"""
import asyncio
import unittest

from support import Phone, World
from relay.engine import Engine
from relay.errors import Refused
from relay.obs import Obs


class Computer(World):
    async def ready(self, level=5):
        f = await self.user()
        o = await self.computer(f, level)
        phone = Phone(self, f)
        await self.seconds(8)
        return f, o, phone

    async def state(self, f):
        return (await f.get('/api/me/state'))[1]

    async def test_setup_has_only_what_the_scene_file_needs(self):
        f = await self.user()
        o = await self.computer(f)
        s = o.setup
        self.assertEqual((set(s), s['push']), ({'name', 'level', 'pull', 'push', 'agent', 'overlay'}, None))
        self.assertTrue(s['pull'].startswith(f"srt://{f.code}.in.irl.test:8891?streamid=read:live/{f.code}:{s['name']}:"))
        self.assertTrue(s['pull'].endswith('&latency=500000'))
        self.assertTrue(s['agent'].startswith('https://live.irl.test/agent#') and s['overlay'].startswith('https://live.irl.test/o#'))
        self.assertEqual(self.channel(f)['mode'], 'obs')
        self.assertEqual(self.config().count(f'action: read, path: live/{f.code}'), 2)            # 電腦，和容器自己轉聲音的
        self.assertEqual([k['kind'] for k in (await f.get('/api/me/keys'))[1]['keys']], ['publish', 'read'])       # 三把碼當成一台電腦

    async def test_a_whole_show(self):
        f, o, phone = await self.ready()
        s = await self.state(f)
        self.assertEqual((s['state'], s['air'], s['agent']), ('ready', 'off', {'scene': 'open', 'streaming': False, 'full': True}))
        s = (await f.post('/api/me/live', do='start'))[1]
        self.assertEqual((s['state'], s['air'], o.streaming, o.scene), ('ok', 'on', True, '實況'))
        self.assertNotIn('forward', self.config())                       # 是 OBS 在送 Twitch，中繼站不能也送

        phone.kbps, phone.rtt = 500, 400.0                               # 線路塞住。線路正常卻這麼低，會說是相機停了
        await self.seconds(8)
        self.assertEqual((o.scene, (await self.state(f))['state']), ('低碼率', 'low'))
        phone.kbps, phone.rtt = 5000, 40.0
        await self.seconds(10)
        self.assertEqual((o.scene, (await self.state(f))['state']), ('實況', 'ok'))
        phone.kbps = 0
        await self.seconds(5)
        self.assertEqual((o.scene, (await self.state(f))['state']), ('馬上回來', 'lost'))
        phone.kbps, o.orders = 5000, []
        await self.seconds(4)
        self.assertEqual(o.scene, '馬上回來')                             # 要穩 5 秒才切回來，太早會看到黑畫面
        await self.seconds(6)
        self.assertEqual(o.orders, [('scene', '實況')])                  # 直接切回去，中間不會先閃一下低碼率

        s = (await f.post('/api/me/live', do='away'))[1]
        self.assertEqual((s['state'], o.scene), ('away', '暫離'))
        phone.kbps = 0
        await self.seconds(8)
        phone.kbps = 5000
        await self.seconds(12)
        self.assertEqual(o.scene, '暫離')                                 # 人在暫離時，絕對不自動切
        self.assertEqual((await f.post('/api/me/live', do='back'))[1]['state'], 'ok')
        s = (await f.post('/api/me/live', do='stop'))[1]
        self.assertEqual((s['state'], s['air'], o.streaming), ('ready', 'off', False))
        lives = self.store.user(f.uid).all('SELECT mode,why,ended_at FROM lives')
        self.assertEqual([(x['mode'], x['why']) for x in lives], [('obs', 'me')])

    async def test_a_late_picture(self):
        """手機的網路在排隊：先換成低碼率，太晚就踢掉手機，觀眾看到馬上回來。手機回來之後自己切回去，OBS 從頭到尾沒有停。"""
        f, o, phone = await self.ready()
        await f.post('/api/me/live', do='start')
        o.orders = []
        phone.rtt, phone.kbps = 11000.0, 900
        await self.seconds(5)
        self.assertEqual(([c.id for c in self.api.kicked], o.scene), ([phone.id], '低碼率'))
        phone.vanish()
        await self.seconds(12)
        self.assertEqual((o.scene, (await self.state(f))['state']), ('馬上回來', 'lost'))
        phone.rtt, phone.kbps = 40.0, 5000
        phone.connect()
        await self.seconds(12)
        s = await self.state(f)
        self.assertEqual((s['state'], s['drops'], o.streaming), ('ok', 0, True))      # 不是電腦那一段的問題，不能算在它頭上
        self.assertEqual(o.orders, [('scene', x) for x in ('低碼率', '馬上回來', '實況')])
        self.assertEqual(s['events'][0]['kind'], 'late')

    async def test_h265_from_the_phone(self):
        """H.265：OBS 會重新編碼，所以可以播。Twitch 不收，改用手機直播時要請對方換成 H.264。"""
        f, o, phone = await self.ready()
        phone.vanish()
        await self.seconds(5)
        phone = Phone(self, f, tracks={'H265': (1920, 1080), 'MPEG-4 Audio': None})
        await self.seconds(8)
        s = await self.state(f)
        self.assertEqual((s['state'], s['phone']['tracks'], s['phone']['ok'], s['phone']['wrong']), ('ready', ['H265', 'MPEG-4 Audio'], True, None))
        self.assertEqual((await f.post('/api/me/live', do='start'))[1]['state'], 'ok')
        s = (await f.post('/api/me/live', do='solo'))[1]
        self.assertEqual((s['state'], s['mode'], s['phone']['ok'], s['phone']['wrong']), ('codec', 'relay', False, 'codec'))
        phone.vanish()
        await self.seconds(3)
        Phone(self, f)                                                   # 在 App 改成 H.264，再按開始
        await self.seconds(8)
        self.assertEqual((await self.state(f))['state'], 'ok')

    async def test_between_weak_and_good_still_shows_the_picture(self):
        f, o, phone = await self.ready()
        await f.post('/api/me/live', do='start')
        phone.kbps = 0
        await self.seconds(6)
        self.assertEqual(o.scene, '馬上回來')
        phone.kbps = 900                                                 # 不到 1000，但看得到
        await self.seconds(10)
        self.assertEqual(o.scene, '低碼率')

    async def test_waits_until_obs_has_the_picture(self):
        f, o, phone = await self.ready()
        await f.post('/api/me/live', do='start')
        phone.vanish()
        await self.seconds(6)
        self.assertEqual(o.scene, '馬上回來')
        o.retry, o.orders = 5, []                                        # OBS 每 5 秒才會再試一次
        phone.connect()
        await self.seconds(8)                                            # 手機已經穩了，但 OBS 才剛接上
        self.assertEqual((o.scene, (await self.state(f))['state']), ('馬上回來', 'join'))
        await self.seconds(5)
        self.assertEqual((o.orders, (await self.state(f))['state']), ([('scene', '實況')], 'ok'))

    async def test_obs_cannot_get_the_picture(self):
        f, o, phone = await self.ready()
        await f.post('/api/me/live', do='start')
        o.pulls = False                                                  # 手機好好的，是電腦那邊拉不到。留在實況會是一片黑
        await self.seconds(4)
        self.assertEqual((o.scene, (await self.state(f))['state']), ('馬上回來', 'join'))
        await self.seconds(62)
        self.assertEqual((await self.state(f))['state'], 'nopull')
        self.assertEqual((await f.post('/api/me/live', do='away'))[1]['state'], 'away')
        self.assertEqual((await f.post('/api/me/live', do='back'))[1]['state'], 'nopull')
        self.assertEqual(o.scene, '馬上回來')
        o.pulls = True
        await self.seconds(5)
        self.assertEqual(o.scene, '馬上回來')                             # 接上了，但是還沒有畫面
        await self.seconds(3)
        self.assertEqual((o.scene, (await self.state(f))['state']), ('實況', 'ok'))

    async def test_start_before_obs_has_the_picture(self):
        f = await self.user()
        o = await self.computer(f)
        o.pulls = False
        Phone(self, f)
        await self.seconds(8)
        s = (await f.post('/api/me/live', do='start'))[1]
        self.assertEqual((s['state'], o.scene, o.streaming), ('join', '馬上回來', True))
        o.pulls = True
        await self.seconds(8)
        self.assertEqual((o.scene, (await self.state(f))['state']), ('實況', 'ok'))

    async def test_answers_but_cannot_start(self):
        f, o, phone = await self.ready()
        o.starts = False
        self.assertEqual((await f.post('/api/me/live', do='start'))[1]['error'], 'nostart')       # 不能說它沒有回應
        self.assertEqual([what for what, _ in o.orders].count('start'), 1)                        # 有回報，只是做不到：不用再說一次
        self.assertEqual((await self.state(f))['air'], 'off')
        o.dead = True
        self.assertEqual((await f.post('/api/me/live', do='start'))[1]['error'], 'noobs')
        o.dead, o.starts = False, True
        self.assertEqual((await f.post('/api/me/live', do='start'))[1]['state'], 'ok')

    async def test_started_and_stopped_at_the_computer(self):
        f, o, phone = await self.ready()
        o.streaming = True
        await o.report()
        await self.seconds(1)
        self.assertEqual((await self.state(f))['air'], 'on')
        o.streaming = False
        await o.report()
        await self.seconds(1)
        s = await self.state(f)
        self.assertEqual((s['air'], s['events'][0]['kind'], s['events'][0]['info']), ('off', 'end', {'by': 'obs'}))

    async def test_without_full_permission(self):
        f, o, phone = await self.ready(level=4)
        self.assertFalse((await self.state(f))['agent']['full'])
        self.assertEqual((await f.post('/api/me/live', do='start'))[1]['error'], 'obslevel')
        o.streaming, o.scene = True, '實況'
        await o.report()
        await self.seconds(1)
        self.assertEqual((await f.post('/api/me/live', do='away'))[1]['state'], 'away')      # 切場景還是可以
        self.assertEqual((await f.post('/api/me/live', do='stop'))[1]['error'], 'obslevel')

    async def test_obs_does_not_answer(self):
        f, o, phone = await self.ready()
        await f.post('/api/me/live', do='start')
        o.dead = True                                                    # 收得到指令，但場景沒有變
        self.assertEqual((await f.post('/api/me/live', do='away'))[1]['error'], 'noobs')
        self.assertEqual((await self.state(f))['state'], 'ok')           # 沒有真的切過去，就不能說已暫離
        await self.seconds(16)
        s = await self.state(f)
        self.assertEqual((s['state'], s['agent'], s['events'][0]['kind']), ('noobs', None, 'noobs'))
        o.dead = False
        await self.seconds(3)
        s = await self.state(f)
        self.assertEqual((s['state'], [e['kind'] for e in s['events']].count('noobs')), ('ok', 1))

    async def test_the_answer_comes_late(self):
        """網路剛恢復，OBS 的回報晚了幾秒才到，之前的指令已經過期了。中繼站自己再說一次，不用請人再按。"""
        f, o, phone = await self.ready()
        await f.post('/api/me/live', do='start')
        o.dead, before = True, len(o.orders)
        press = asyncio.ensure_future(f.post('/api/me/live', do='away'))
        await self.until(lambda: any(d['t'] == 'do' and d['scene'] == '暫離' for d in o.heard))
        await asyncio.sleep(.7)                                          # 比等一個指令的時間（obs.WAIT）久
        self.assertFalse(press.done())
        o.dead = False
        await o.tell()
        status, s = await press
        self.assertEqual((status, s.get('state'), o.scene, o.orders[before:]), (200, 'away', '暫離', [('scene', '暫離')]))

    async def test_the_page_reconnects_while_we_ask(self):
        f, o, phone = await self.ready()
        await f.post('/api/me/live', do='start')
        o.dead = True                                                    # 舊的那一條卡住了
        press = asyncio.ensure_future(f.post('/api/me/live', do='stop'))
        await self.until(lambda: any(d['t'] == 'do' and d['what'] == 'stop' for d in o.heard))
        again = await self.computer(f, setup=o.setup, scene='實況', streaming=True)
        status, s = await press
        self.assertEqual((status, s.get('air'), again.streaming, again.orders), (200, 'off', False, [('stop', None)]))

    async def test_busy_does_not_mean_stopped(self):
        f, o, phone = await self.ready()
        await f.post('/api/me/live', do='start')
        was = await self.state(f)
        o.busy = True                                                    # OBS 還在播，只是忙到沒有回答控制頁
        await self.seconds(14)
        s = await self.state(f)
        self.assertEqual([s[k] for k in ('state', 'air', 'since', 'agent')], ['ok', 'on', was['since'], was['agent']])
        await self.seconds(4)
        s = await self.state(f)
        self.assertEqual([s[k] for k in ('state', 'air', 'since', 'agent')], ['noobs', 'on', was['since'], None])      # 太久了，要說看不到
        o.busy = False
        await self.seconds(2)
        s = await self.state(f)
        self.assertEqual([s[k] for k in ('state', 'air', 'since', 'agent')], ['ok', 'on', was['since'], was['agent']])
        self.assertEqual(self.store.user(f.uid).val('SELECT count(*) FROM lives'), 1)                       # 從頭到尾是同一場

    async def test_page_comes_back_long_after_the_show(self):
        """網站太久看不到 OBS，當作下播；人在這段時間自己停了 OBS。控制頁連回來時，不能照它最後的樣子又記一場。"""
        f, o, phone = await self.ready()
        await f.post('/api/me/settings', offair=5)
        await f.post('/api/me/live', do='start')
        o.dead = True
        await o.ws.close()
        await self.seconds(5 * 60 + 10)
        self.assertEqual((await self.state(f))['air'], 'off')
        ws = await self.door('/ws/agent', o.setup['agent'].split('#')[1])
        await ws.receive_json(timeout=5)
        await self.seconds(2)
        self.assertEqual((await self.state(f))['air'], 'off')
        for streaming, air, n in (False, 'off', 1), (True, 'on', 2):     # 真的還在播的話，照樣認得出來
            await ws.send_json({'t': 'obs', 'level': 5, 'scenes': o.SCENES, 'scene': '實況', 'streaming': streaming})
            self.assertEqual((await ws.receive_json(timeout=5))['t'], 'ok')
            await self.seconds(2)
            self.assertEqual(((await self.state(f))['air'], self.store.user(f.uid).val('SELECT count(*) FROM lives')), (air, n))

    async def test_page_comes_back_during_the_show(self):
        f, o, phone = await self.ready()
        other = (await f.post('/api/me/obs', label='另一台'))[1]
        since = (await f.post('/api/me/live', do='start'))[1]['since']
        for setup in o.setup, other:                                     # 同一台斷線又連回來；換成另一台
            ws = await self.door('/ws/agent', setup['agent'].split('#')[1])
            self.assertEqual((await ws.receive_json(timeout=5))['t'], 'hello')
            await self.seconds(2)                                        # 還沒回報：不能當作 OBS 停了，把這一場結束掉
            s = await self.state(f)
            self.assertEqual((s['air'], s['since'], [e for e in s['events'] if e['kind'] == 'end']), ('on', since, []))
            await ws.send_json({'t': 'obs', 'level': 5, 'scenes': o.SCENES, 'scene': '實況', 'streaming': True})
            self.assertEqual((await ws.receive_json(timeout=5))['t'], 'ok')
            await self.seconds(2)
            self.assertEqual((await self.state(f))['state'], 'ok')
        await ws.send_json({'t': 'obs', 'level': 5, 'scenes': o.SCENES, 'scene': '實況', 'streaming': False})
        self.assertEqual((await ws.receive_json(timeout=5))['t'], 'ok')
        await self.seconds(1)
        self.assertEqual((await self.state(f))['air'], 'off')

    async def test_page_closed_a_moment_ago(self):
        f, o, phone = await self.ready()
        await f.post('/api/me/live', do='start')
        await o.ws.close()                                               # 電腦剛關掉，這裡還不知道
        self.assertEqual((await f.post('/api/me/live', do='away'))[1]['error'], 'noobs')
        phone.kbps = 0
        await self.seconds(8)                                            # 想自動切場景也切不過去：不要一直試
        self.assertFalse([x for x in self.logged if '失敗' in x])
        self.assertLessEqual(len([x for x in self.logged if '沒有做' in x]), 1)

    async def test_computer_dies_and_the_phone_takes_over(self):
        f, o, phone = await self.ready()
        await f.post('/api/me/live', do='start')
        o.dead = True
        await self.seconds(20)
        s = (await f.post('/api/me/live', do='solo'))[1]
        self.assertEqual((s['state'], s['mode'], s['solo'], s['air']), ('ok', 'relay', 'obs', 'on'))
        self.assertIn('forward', self.config())
        self.assertNotIn(phone.id, [c.id for c in self.api.kicked])      # 手機不會被踢
        self.assertEqual(self.store.user(f.uid).val('SELECT count(*) FROM lives'), 1)                       # 還是同一場
        o.dead = False                                                   # 電腦回來了，OBS 還在播：讓它停，不然會搶同一個頻道
        await o.report()
        await self.seconds(2)
        self.assertFalse(o.streaming)
        self.assertEqual(self.channel(f)['air'], 'on')
        await f.post('/api/me/live', do='stop')
        self.assertEqual(self.channel(f)['mode'], 'obs')                 # 下一場還是用電腦播
        self.assertNotIn('forward', self.config())

    async def test_connect_again(self):
        """重新連接畫面：踢掉 OBS 接收手機畫面的連線，它會自己再接上，不算斷線。聊天室的 !f 沒有用的時候不做，並說明原因。"""
        async def ask():
            try:
                await self.engine.do(f.uid, 'rewire', by='chat')
            except Refused as e:
                return e.code
        f, o, phone = await self.ready()
        reader = f'read-{f.uid}'
        await f.post('/api/me/live', do='start')
        await self.seconds(30)
        self.assertIsNone(await ask())
        self.assertEqual([c.id for c in self.api.kicked], [reader])
        o.pulls = False                                                  # OBS 要過幾秒，才會自己再接上
        await self.seconds(4)
        s = await self.state(f)
        self.assertEqual((o.scene, s['state'], s['events'][0]['kind'], s['events'][0]['info']), ('馬上回來', 'join', 'rewire', {'by': 'chat'}))
        self.assertEqual(await ask(), 'rewired')
        o.pulls = True
        await self.seconds(25)
        s = await self.state(f)
        self.assertEqual((o.scene, s['state'], s['drops']), ('實況', 'ok', 0))
        self.assertEqual(await ask(), 'rewired')                         # 還沒滿 30 秒
        await self.seconds(1)
        self.assertIsNone(await ask())

        await self.seconds(31)                                           # 沒有用的時候：問題在手機的訊號
        for kbps, state in (780, 'low'), (300, 'frozen'), (0, 'lost'):
            phone.kbps = kbps
            await self.seconds(20)
            self.assertEqual(((await self.state(f))['state'], await ask()), (state, 'phoneweak'))
        phone.vanish()
        await self.seconds(15)
        self.assertEqual(await ask(), 'nophone')
        phone.kbps = 5000
        phone.connect()
        o.pulls = False
        await self.seconds(20)
        self.assertEqual(await ask(), 'noread')                          # OBS 本來就沒有在接收
        o.pulls = True
        await self.seconds(20)
        self.assertEqual([c.id for c in self.api.kicked], [reader] * 2)
        for _ in range(2):                                               # 網頁上的按鈕看得到現在的狀況，不用等
            self.assertEqual((await f.post('/api/me/live', do='rewire'))[0], 200)
            await self.seconds(1)
        self.assertEqual([c.id for c in self.api.kicked], [reader] * 4)
        self.assertEqual((await self.state(f))['events'][0]['info'], {'by': 'me'})
        self.assertNotIn(phone.id, [c.id for c in self.api.kicked])

    async def test_only_the_control_page(self):
        """控制頁沒有連上，OBS 還在播：可以單獨再產生一個。不換直播方式，也不動 OBS 正在用的其他碼，所以直播中也可以。"""
        f, o, phone = await self.ready()
        await f.post('/api/me/live', do='start')
        o.dead, page = True, o.ws                                        # 替身的控制頁不見了，OBS 照樣拉畫面
        await page.close()
        o.pull = lambda phones: [self.reader]
        self.reader = next(c for c in self.api.list if c.path == f'live/{f.code}' and c.state == 'read')
        await self.seconds(20)
        s = await self.state(f)
        self.assertEqual((s['state'], s['agent'], s['obs'] is not None), ('noobs', None, True))              # 網頁靠這兩個分辨是 OBS 不見了，還是只有控制頁
        before = dict(self.channel(f)), self.config()
        status, r = await f.post('/api/me/obs', label='電腦', agent=True)
        self.assertEqual((status, set(r)), (200, {'name', 'agent'}))
        self.assertTrue(r['agent'].startswith('https://live.irl.test/agent#'))
        self.assertEqual((dict(self.channel(f)), self.config()), before)
        self.assertEqual([k['kind'] for k in (await f.get('/api/me/keys'))[1]['keys']], ['publish', 'read', 'agent'])
        self.assertEqual((await self.state(f))['events'][0]['kind'], 'agent')
        again = await self.computer(f, setup={**o.setup, 'agent': r['agent']}, streaming=True, scene='實況')
        await self.seconds(8)
        self.assertEqual((await f.post('/api/me/live', do='away'))[1]['state'], 'away')
        self.assertEqual(again.scene, '暫離')
        self.assertEqual((await f.post('/api/me/revoke', name=r['name']))[0], 200)                           # 可以單獨作廢，直播不受影響
        for _ in range(500):
            if again.closed:
                break
            await asyncio.sleep(.01)
        self.assertEqual((again.closed, self.channel(f)['air'], self.api.kicked), (4001, 'on', []))
        self.assertEqual([(await f.post('/api/me/obs', label='電腦', agent=True))[0] for _ in range(4)], [200, 200, 200, 409])
        for odd in 'true', 1, None:                                      # 不是剛好 true 的，就是要加整台電腦：直播中還是不行
            self.assertEqual((await f.post('/api/me/obs', label='電腦', agent=odd))[1]['error'], 'onair')

    async def test_a_control_page_alone_is_not_a_computer(self):
        """只補了一個控制頁，沒有拉畫面的碼：還是要說電腦沒有設定好，不能說 OBS 沒有連上。"""
        f = await self.user()
        await f.post('/api/me/settings', mode='obs')
        self.assertEqual((await f.post('/api/me/obs', label='電腦', agent=True))[0], 200)
        self.assertFalse((await self.state(f))['pc'])
        self.assertEqual((await f.post('/api/me/obs', label='電腦'))[0], 200)
        self.assertTrue((await self.state(f))['pc'])

    async def test_solo_needs_a_twitch_key_and_a_phone(self):
        f = await self.user(key=None)
        await self.computer(f)
        self.assertEqual((await f.post('/api/me/live', do='solo'))[1]['error'], 'notarget')
        await f.post('/api/me/target', key='live_1234567890_abc')                 # 假的。gitleaks:allow
        self.assertEqual((await f.post('/api/me/live', do='solo'))[1]['error'], 'nophone')

    async def test_only_one_control_page(self):
        f, o, phone = await self.ready()
        again = await self.computer(f, setup=o.setup)
        for _ in range(500):
            if o.closed:
                break
            await asyncio.sleep(.01)
        self.assertEqual(o.closed, 4002)                                 # 舊的收到 4002，不會再連回來搶
        await f.post('/api/me/live', do='start')
        self.assertEqual((again.streaming, o.streaming), (True, False))

    async def test_revoke_the_computer(self):
        f, o, phone = await self.ready()
        overlay = await self.door('/ws/o', o.setup['overlay'].split('#')[1])
        self.assertEqual((await overlay.receive_json(timeout=5))['t'], 'o')
        self.assertEqual((await f.post('/api/me/revoke', name=o.setup['name']))[0], 200)
        for _ in range(200):
            if o.closed and overlay.closed:
                break
            if not overlay.closed:
                await overlay.receive(timeout=5)
            await asyncio.sleep(.01)
        self.assertEqual((o.closed, overlay.close_code), (4001, 4001))
        self.assertEqual(self.config().count(f'action: read, path: live/{f.code}'), 1)
        self.assertEqual([k['kind'] for k in (await f.get('/api/me/keys'))[1]['keys']], ['publish'])

    async def test_every_report_is_answered(self):
        f = await self.user()
        ws = await self.door('/ws/agent', (await f.post('/api/me/obs'))[1]['agent'].split('#')[1])
        hello = await ws.receive_json(timeout=5)
        self.assertEqual((hello['t'], hello['lang'], hello['names']['brb'], hello['auto']), ('hello', 'tw', ['馬上回來', '马上回来'], ['live', 'low', 'brb']))
        self.assertIsNone((await self.state(f))['agent'])                # 連上了，但是還不知道 OBS 是什麼樣子：不能說「OBS 不允許從這裡開始」
        await ws.send_json({'t': 'obs', 'level': 5, 'scenes': ['實況'], 'scene': '實況', 'streaming': False})
        self.assertEqual(await ws.receive_json(timeout=5), {'t': 'ok', 'alone': True})
        self.assertEqual((await self.state(f))['agent'], {'scene': 'live', 'streaming': False, 'full': True})
        await f.post('/api/me/scenes', brb='實況')                       # 在網站上改了：控制頁馬上知道，只說一次
        for new in {'names': {'open': [], 'live': [], 'low': [], 'brb': ['實況'], 'away': [], 'end': []}}, {}:
            await ws.send_json({'t': 'obs', 'level': 5, 'scenes': ['實況'], 'scene': '實況', 'streaming': False})
            self.assertEqual(await ws.receive_json(timeout=5), {'t': 'ok', 'alone': True, **new})

    async def test_own_scenes(self):
        """用自己原本的場景，名稱都不一樣：在網站選好哪個場景做什麼用，就跟範本一樣會自動切換。"""
        f = await self.user()
        self.assertEqual((await f.get('/api/me/scenes'))[1], {'all': None, 'now': {}, 'mine': {}})        # OBS 還沒連上
        own = ['等一下就開始', '主畫面', '電腦遊戲', '斷線', '休息']
        o, phone = await self.computer(f, SCENES=own, scene='主畫面'), Phone(self, f)
        await self.seconds(8)
        self.assertEqual((await f.get('/api/me/scenes'))[1], {'all': own, 'now': {}, 'mine': {}})
        self.assertEqual((await self.state(f))['agent']['scene'], '')
        o.mine = {'live': '主畫面', 'brb': '斷線', 'away': '休息'}
        for use, name in o.mine.items():
            status, r = await f.post('/api/me/scenes', **{use: name})
        self.assertEqual((status, r), (200, {'all': own, 'now': o.mine, 'mine': o.mine}))

        s = (await f.post('/api/me/live', do='start'))[1]
        self.assertEqual((s['state'], s['agent']['scene'], o.scene), ('ok', 'live', '主畫面'))
        phone.kbps = 0
        await self.seconds(6)
        self.assertEqual((o.scene, (await self.state(f))['state']), ('斷線', 'lost'))
        phone.kbps = 5000
        await self.seconds(20)
        self.assertEqual((o.scene, (await self.state(f))['state']), ('主畫面', 'ok'))
        await f.post('/api/me/live', do='away')
        self.assertEqual((o.scene, (await self.state(f))['state']), ('休息', 'away'))
        await f.post('/api/me/live', do='back')
        self.assertEqual(o.scene, '主畫面')
        phone.kbps, phone.rtt = 500, 400.0                               # 訊號變弱，可是沒有選這時候用的場景：留在原處
        await self.seconds(8)
        self.assertEqual((o.scene, (await self.state(f))['state']), ('主畫面', 'low'))
        o.scene, phone.kbps = '電腦遊戲', 0                              # 人自己切到別的場景：手機斷線也不動
        await o.report()
        await self.seconds(10)
        self.assertEqual(o.scene, '電腦遊戲')

        # 一個場景只有一種用途。選給別的，原本的就空出來
        r = (await f.post('/api/me/scenes', low='斷線'))[1]
        self.assertEqual(r['now'], {'live': '主畫面', 'low': '斷線', 'away': '休息'})
        self.assertEqual((await f.post('/api/me/scenes', low=''))[1]['now'], {'live': '主畫面', 'away': '休息'})
        for bad in {'other': '主畫面'}, {'live': 5}, {'live': 'x' * 201}, {'live': None}:
            self.assertEqual((await f.post('/api/me/scenes', **bad))[0], 400, bad)
        self.assertEqual((await f.get('/api/me/scenes'))[1]['now'], {'live': '主畫面', 'away': '休息'})

    async def test_own_scenes_without_a_live_one(self):
        """沒有選「實況」：什麼都不自動切。切到「馬上回來」的話，就回不來了。"""
        f = await self.user()
        o, phone = await self.computer(f, SCENES=['主畫面', '斷線'], scene='主畫面'), Phone(self, f)
        o.mine = {'low': '主畫面', 'brb': '斷線'}
        await f.post('/api/me/scenes', **o.mine)
        o.streaming = True
        await o.report()
        await self.seconds(8)
        self.assertEqual(((await self.state(f))['agent']['scene'], (await self.state(f))['air']), ('low', 'on'))
        phone.kbps, o.orders = 0, []
        await self.seconds(10)
        self.assertEqual((o.scene, o.orders), ('主畫面', []))
        self.assertEqual((await f.post('/api/me/live', do='back'))[1]['error'], 'noscene')

    async def test_own_scenes_and_the_phone_never_came(self):
        """照自己原本的方式直播，OBS 裡剛好開著控制頁：手機這一場沒有連過中繼站，就不動它的場景。連上之後才開始切。"""
        f = await self.user()
        o, phone = await self.computer(f, SCENES=['準備中', '主畫面', '斷線', '休息'], scene='主畫面'), None
        o.mine = {'live': '主畫面', 'brb': '斷線', 'away': '休息'}
        await f.post('/api/me/scenes', **o.mine)
        points = self.engine.live(self.channel(f)).points
        for show in 1, 2:                                                # 上一場連過的不算，每一場都從頭看
            o.streaming, o.end, o.scene, o.orders, drawn = True, '', '主畫面', [], len(points)
            await o.report()
            await self.seconds(30)
            await o.report()
            s = await self.state(f)
            self.assertEqual((s['state'], s['air'], s['agent']['scene'], o.orders), ('absent', 'on', 'live', []), show)
            self.assertFalse(o.heard[-1]['alone'])                       # 連不到中繼站的時候，控制頁也不能自己切
            self.assertEqual(len(points), drawn)                         # 圖上不能說觀眾看到「馬上回來」
            self.assertEqual((await f.post('/api/me/live', do='away'))[1]['state'], 'away')          # 人按的還是照做
            self.assertEqual(((await f.post('/api/me/live', do='back'))[1]['state'], o.scene), ('absent', '主畫面'))

            if phone:
                phone.connect()
            else:
                phone = Phone(self, f)
            await self.seconds(12)
            self.assertEqual((o.scene, (await self.state(f))['state']), ('主畫面', 'ok'))
            phone.vanish()
            await self.seconds(6)
            await o.report()
            self.assertEqual((o.scene, (await self.state(f))['state'], o.heard[-1]['alone']), ('斷線', 'lost', True))
            await o.stops('asked')
            await self.seconds(2)
            self.assertEqual((await self.state(f))['air'], 'off')

    async def test_template_before_the_phone_comes(self):
        """用範本的話，「實況」裡一定是手機的畫面：還沒連手機就在電腦上開始，照樣先放「馬上回來」，連上了自己切過去。"""
        f = await self.user()
        o = await self.computer(f, scene='實況')
        o.streaming = True
        await o.report()
        await self.seconds(4)
        await o.report()
        self.assertEqual((o.scene, (await self.state(f))['state'], o.heard[-1]['alone']), ('馬上回來', 'absent', True))
        Phone(self, f)
        await self.seconds(15)
        self.assertEqual((o.scene, (await self.state(f))['state']), ('實況', 'ok'))

    async def test_a_new_program_knows_whether_the_phone_came(self):
        """中繼站的程式在直播中重開：看時間軸就知道手機這一場來過沒有。"""
        def used():
            return Engine(self.conf, self.store, self.api, self.applier).live(self.channel(f)).used
        f, o, phone = await self.ready()
        await f.post('/api/me/live', do='start')
        phone.vanish()                                                   # 開播之前就連上了，直播中才斷線
        await self.seconds(5)
        self.assertTrue(used())
        await f.post('/api/me/live', do='stop')
        await self.seconds(2)
        o.streaming, o.end = True, ''
        await o.report()
        await self.seconds(5)
        self.assertEqual(((await self.state(f))['air'], used()), ('on', False))
        phone.connect()
        await self.seconds(2)
        self.assertTrue(used())

    async def test_strange_reports(self):
        f, o, phone = await self.ready()
        for bad in [1], 'x', None, {'t': 'obs', 'level': 'five', 'scenes': 'x', 'scene': 5}, {'scenes': 5}, {'level': 99, 'scenes': [{}, 1, None], 'scene': [], 'streaming': 'yes'}:
            await o.ws.send_json(bad)
        await asyncio.sleep(.1)
        s = await self.state(f)
        self.assertEqual((s['state'], s['agent']), ('ready', {'scene': '', 'streaming': False, 'full': False}))

    async def test_two_users(self):
        a, oa, _ = await self.ready()
        b = await self.user('bob', key='live_bobbobbobbob')
        ob = await self.computer(b)
        Phone(self, b)
        await self.seconds(8)
        await a.post('/api/me/live', do='start')
        self.assertEqual((oa.streaming, ob.streaming), (True, False))
        self.assertEqual((await self.state(b))['air'], 'off')


class Scenes(unittest.TestCase):
    ALL = ['開場', '實況', '低碼率', '馬上回來', '暫離', '收播']

    def seen(self, mine, scenes, at=''):
        o = Obs('k', None, mine)
        o.heard({'scenes': scenes, 'scene': at})
        return o

    def test_by_name(self):
        both = {'live': '實況', 'brb': '馬上回來'}
        self.assertEqual(self.seen({}, self.ALL, '低碼率').names, dict(zip(('open', 'live', 'low', 'brb', 'away', 'end'), self.ALL)))
        self.assertEqual(self.seen({}, self.ALL, '低碼率').scene, 'low')
        self.assertEqual((self.seen({}, ['直播', '马上回来'], '直播').names, self.seen({}, ['直播', '马上回来'], '直播').scene), ({'live': '直播', 'brb': '马上回来'}, 'live'))
        o = self.seen({}, ['實況', '馬上回來', '別的'], '別的')
        self.assertEqual((o.names, o.scene, o.words['away']), (both, '', ['暫離', '暂离']))                # 沒有自己指定過：缺的要說

    def test_chosen(self):
        o = self.seen({'live': '主畫面', 'brb': '斷線'}, ['主畫面', '斷線', '實況', '暫離'], '實況')
        self.assertEqual((o.names, o.scene), ({'live': '主畫面', 'brb': '斷線', 'away': '暫離'}, ''))       # 指定的優先，「實況」就不算了；沒指定的照名稱找
        self.assertEqual((o.words['low'], o.words['end']), ([], []))                                     # 沒選的就是不用，不必說缺了
        o = self.seen({'low': '實況'}, self.ALL, '實況')                                                  # 名稱是實況，可是選來當低碼率
        self.assertEqual((o.scene, 'live' in o.names, o.names['low']), ('low', False, '實況'))
        o = self.seen({'away': ''}, self.ALL, '暫離')                                                     # 不要切過去
        self.assertEqual(('away' in o.names, o.scene, o.words['away']), (False, '', []))

    def test_chosen_but_not_there(self):
        mine = {'live': '主畫面', 'brb': '斷線'}
        o = self.seen(mine, self.ALL, '實況')                                                             # 換成範本的場景群組：照名稱找
        self.assertEqual((o.scene, o.names['brb']), ('live', '馬上回來'))
        o = self.seen(mine, ['主畫面（新）', '斷線'], '主畫面（新）')                                       # 改過名稱：要說找不到
        self.assertEqual((o.scene, o.names, o.words['live']), ('', {'brb': '斷線'}, ['主畫面']))
        o.choose({**mine, 'live': '主畫面（新）'})
        self.assertEqual((o.scene, o.names['live']), ('live', '主畫面（新）'))


class Doors(World):
    async def test_4_wrong_code_or_wrong_kind(self):
        f = await self.user()
        setup = (await f.post('/api/me/obs'))[1]
        loc = (await f.post('/api/me/loc'))[1]
        agent, overlay = setup['agent'].split('#')[1], setup['overlay'].split('#')[1]
        read = setup['pull'].split(':')[5].split('&')[0]
        for path, good in ('/ws/agent', agent), ('/ws/o', overlay):
            for bad in {'agent': agent, 'overlay': overlay, 'loc': loc['pass'], 'publish': f.secret, 'read': read, 'cookie': f.cookie, 'x': 'x' * 32, 'n': None, 'l': [1]}.values():
                if bad == good:
                    continue
                ws = await self.door(path, bad)
                m = await ws.receive(timeout=5)
                self.assertEqual((m.type.name, m.data), ('CLOSE', 4001), path)

    async def test_6_wrong_origin(self):
        f = await self.user()
        setup = (await f.post('/api/me/obs'))[1]
        for path, code in ('/ws/agent', setup['agent']), ('/ws/o', setup['overlay']):
            with self.assertRaises(Exception) as e:
                await self.door(path, code.split('#')[1], origin='https://gps.irl.test')
            self.assertEqual(e.exception.status, 403)

    async def test_13_disabled(self):
        f = await self.user()
        o = await self.computer(f)
        overlay = await self.door('/ws/o', o.setup['overlay'].split('#')[1])
        await overlay.receive_json(timeout=5)
        await self.admin('disable', who=f.uid)
        while not overlay.closed:
            await overlay.receive(timeout=5)
        self.assertEqual(overlay.close_code, 4001)
        for _ in range(200):
            if o.closed:
                break
            await asyncio.sleep(.01)
        self.assertEqual(o.closed, 4001)


class Watching(World):
    """只用手機直播，另外在電腦上看手機的畫面。"""

    async def test_it_changes_nothing_else(self):
        f = await self.user()
        Phone(self, f)
        await self.seconds(8)
        self.assertEqual(self.channel(f)['air'], 'on')
        status, r = await f.post('/api/me/obs', label='客廳', watch=True)          # 直播中也可以
        self.assertEqual((status, set(r)), (200, {'name', 'pull'}))
        self.assertIn(f'streamid=read:live/{f.code}:{r["name"]}:', r['pull'])
        self.assertEqual((self.channel(f)['mode'], self.channel(f)['air']), ('relay', 'on'))
        self.assertEqual([k['kind'] for k in self.accounts.keys(f.uid)], ['publish', 'read'])      # 沒有控制頁，也沒有浮層
        self.assertIn(f'action: read, path: live/{f.code}', self.config())
        self.assertEqual((await f.post('/api/me/obs', label='電腦'))[0], 409)       # 會改直播方式的，直播中還是不行
        self.assertEqual((await f.post('/api/me/obs', label='電腦', watch='true'))[0], 409)

    async def test_no_computer_yet(self):
        f = await self.user()

        async def pc():
            return (await f.get('/api/me/state'))[1]['pc']
        self.assertTrue(await pc())                                      # 只用手機，不需要電腦
        await f.post('/api/me/settings', mode='obs')
        self.assertFalse(await pc())
        await f.post('/api/me/obs', label='客廳', watch=True)             # 只能看畫面的不算
        self.assertFalse(await pc())
        name = (await f.post('/api/me/obs', label='電腦'))[1]['name']
        self.assertTrue(await pc())
        await f.post('/api/me/revoke', name=name)
        self.assertFalse(await pc())


if __name__ == '__main__':
    unittest.main()

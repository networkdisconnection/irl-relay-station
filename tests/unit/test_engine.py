"""一場直播從頭到尾：手機、設定檔、狀態。用假的時鐘，不用真的等。"""
import asyncio
import time
import unittest

from support import KEY, Phone, World


class OnePhone(World):
    async def test_a_whole_show(self):
        f = await self.user()
        self.assertNotIn('forward', self.config())                       # 沒在播，絕對不能有 forward
        phone = Phone(self, f)
        await self.seconds(8)
        self.assertEqual(self.channel(f)['air'], 'on')
        self.assertIn(f'#{KEY}"', self.path_config(f'out/{f.code}'))
        self.assertEqual((await f.get('/api/me/state'))[1]['state'], 'ok')

        phone.kbps = 0                                                   # 斷訊
        await self.seconds(5)
        self.assertEqual((await f.get('/api/me/state'))[1]['state'], 'lost')
        phone.vanish()
        await self.seconds(60)
        s = (await f.get('/api/me/state'))[1]
        self.assertEqual((s['state'], self.channel(f)['air']), ('lost', 'on'))
        self.assertTrue(530 <= s['left'] <= 545, s['left'])
        phone.kbps = 5000
        phone.connect()                                                  # 連回來，同一場
        await self.seconds(10)
        self.assertEqual((await f.get('/api/me/state'))[1]['state'], 'ok')

        phone.vanish()                                                   # 按停止
        await self.seconds(2)
        s = (await f.get('/api/me/state'))[1]
        self.assertEqual(s['state'], 'ending')
        await self.seconds(125)
        self.assertEqual(self.channel(f)['air'], 'off')
        self.assertNotIn('forward', self.config())
        lives = self.store.user(f.uid).all('SELECT * FROM lives')
        self.assertEqual([(x['why'], x['mode']) for x in lives], [('stop', 'relay')])
        self.assertIsNotNone(lives[0]['ended_at'])
        self.assertGreater(lives[0]['rx'], 0)

    async def test_no_trial_no_auto_start(self):
        f = await self.user(tried=False)
        Phone(self, f)
        await self.seconds(10)
        self.assertEqual(self.channel(f)['air'], 'off')
        self.assertEqual((await f.post('/api/me/live', do='start'))[0], 200)       # 自己按還是可以
        self.assertEqual(self.channel(f)['air'], 'on')

    async def test_trial(self):
        f = await self.user(tried=False)
        self.assertEqual((await f.post('/api/me/live', do='trial'))[1]['state'], 'trial')
        self.assertIn(f'#{KEY}?bandwidthtest=true"', self.path_config(f'out/{f.code}'))
        status, r = await f.post('/api/me/live', do='tried')
        self.assertEqual((status, r['error']), (409, 'nophone'))         # 手機還沒連過，不算試播成功
        phone = Phone(self, f)
        await self.seconds(65)
        s = (await f.get('/api/me/state'))[1]
        self.assertEqual((s['state'], s['line']['good'], s['line']['secs']), ('trial', True, 60))
        self.assertEqual((await f.post('/api/me/live', do='tried'))[0], 200)
        await self.seconds(10)
        self.assertEqual(self.channel(f)['air'], 'off')                  # 手機還在推：這一次不會自動開播
        self.assertNotIn('forward', self.config())
        phone.vanish()
        await self.seconds(3)
        phone.connect()
        await self.seconds(8)
        self.assertEqual(self.channel(f)['air'], 'on')                   # 下一次按開始才會
        self.assertNotIn('bandwidthtest', self.config())

    async def test_second_trial_never_becomes_a_real_show(self):
        f = await self.user()                                          # 以前試播成功過
        await f.post('/api/me/live', do='trial')
        Phone(self, f)
        await self.seconds(20)
        self.clock += 900                                                # 試播太久，自動結束，但手機還在推
        await self.seconds(10)
        self.assertEqual(self.channel(f)['air'], 'off')

    async def test_bad_line_is_reported(self):
        f = await self.user(tried=False)
        await f.post('/api/me/live', do='trial')
        Phone(self, f, kbps=2000)
        await self.seconds(65)
        line = (await f.get('/api/me/state'))[1]['line']
        self.assertEqual((line['good'], line['slow'], line['kbps']), (False, True, 2000))

    async def test_line_passes_after_lowering_the_bitrate(self):
        f = await self.user(tried=False)                               # 網路不夠時，懶人包請他調低到 2,500。照做之後要過得了
        await f.post('/api/me/live', do='trial')
        Phone(self, f, kbps=2500)
        await self.seconds(65)
        line = (await f.get('/api/me/state'))[1]['line']
        self.assertEqual((line['good'], line['slow'], line['kbps']), (True, False, 2500))

    async def test_a_refused_phone_is_told_why(self):
        f = await self.user(tried=False)
        log = self.conf.logs / 'mediamtx.log'

        def line(why, ago=5, who='203.0.113.9'):
            at = time.strftime('%Y/%m/%d %H:%M:%S', time.gmtime(self.clock - ago))
            return f'{at} INF [SRT] [conn {who}:4242] opened\n{at} INF [SRT] [conn {who}:4242] closed: {why}\n'

        async def refused():
            await self.seconds(1)                                        # 同一秒只看一次
            return (await f.get('/api/me/state'))[1]['refused']

        await self.seconds(60)
        self.assertIsNone(await refused())                               # 還沒有 log
        wrong, bond = 'failed to authenticate: authentication failed', '172.31.77.6'
        for text, want in (
                (line('passphrase not provided by client'), 'nopass'), (line('invalid passphrase'), 'nopass'), (line(wrong), 'badcode'),
                (line('passphrase not provided by client') + line(wrong, 1), 'nopass'),      # 兩種都有：連線碼對的那個比較可能是本人
                (line('passphrase not provided by client', who=bond), 'bonded'), (line('invalid passphrase', who=bond), 'nopass'), (line(wrong, who=bond), 'badcode'),       # 同時用兩個網路，App 沒有送出密碼
                (line('passphrase not provided by client', who=bond) + line(wrong), 'bonded'), (line('passphrase not provided by client', who=bond) + line('passphrase not provided by client'), 'nopass'),
                ('x' * 40_000 + '\n' + line(wrong), 'badcode'), (line(wrong) + 'y' * 40_000, None),      # 只看最後一段
                (line('passphrase not provided by client', 60), None), (line('EOF'), None), (line(wrong, who='127.0.0.1'), None), (line('i/o timeout'), None), ('', None)):
            log.write_text(text)
            self.assertEqual(await refused(), want, text[-120:])
        log.write_text(line('passphrase not provided by client'))
        phone = Phone(self, f)
        await self.seconds(3)
        self.assertIsNone(await refused())                               # 手機已經連上，就不用再說
        phone.vanish()
        await self.seconds(2)
        self.assertIsNone(await refused())                               # 連上之前的事，已經解決了
        log.write_text(line('passphrase not provided by client', 0))
        self.assertEqual(await refused(), 'nopass')
        other = await self.user('bob')
        self.assertEqual(await refused(), 'nopass')
        await other.post('/api/me/live', do='trial')
        self.assertIsNone(await refused())                               # 別人正在試播，多半是那一位的手機
        self.assertEqual((await other.get('/api/me/state'))[1]['refused'], None)      # 那個頻道剛建好，比這次被拒絕還晚
        log.write_text(line('passphrase not provided by client', 0))
        await self.seconds(1)
        self.assertEqual((await other.get('/api/me/state'))[1]['refused'], 'nopass')

    async def test_away_and_back(self):
        f = await self.user()
        Phone(self, f)
        await self.seconds(8)
        writer = f'  out/{f.code}'
        self.assertIn(f'path: out/{f.code}', self.config())
        s = (await f.post('/api/me/live', do='away'))[1]
        self.assertEqual(s['state'], 'away')
        self.assertNotIn(f'action: publish, path: out/{f.code}', self.config())
        self.assertIn('forward', self.path_config(f'out/{f.code}'), writer)       # Twitch 還連著，播離線卡
        self.assertFalse([c for c in self.api.kicked if c.path.startswith('live/')])     # 手機沒有被踢
        s = (await f.post('/api/me/live', do='back'))[1]
        self.assertEqual(s['state'], 'ok')
        self.assertIn(f'action: publish, path: out/{f.code}', self.config())

    async def test_away_that_is_applied_later(self):
        """按暫離的時候，新的設定檔沒有換上去：觀眾還看得到鏡頭，就不能說已經暫離。換好之後，要自己把畫面拿掉。"""
        f = await self.user()
        Phone(self, f)
        await self.seconds(8)
        picture = next(c for c in self.api.list if c.path == f'out/{f.code}')
        self.writers = lambda: [] if picture in self.api.kicked else [picture]       # 跟真的一樣：已經接上的，沒有人踢就一直在
        state = lambda: f.get('/api/me/state')  # noqa: E731
        self.applier._seen = lambda ver: asyncio.sleep(0, False)
        for _ in range(2):                                               # 再按一次也一樣，不能回答「已暫離」
            status, r = await f.post('/api/me/live', do='away')
            self.assertEqual((status, r['error']), (503, 'notlive'))
            await self.seconds(3)
            self.assertEqual((await state())[1]['state'], 'ok')
        self.assertFalse(self.api.kicked)
        del self.applier._seen
        await self.until(lambda: self.applier.ok)
        await self.seconds(2)
        self.assertEqual((self.api.kicked, (await state())[1]['state']), ([picture], 'away'))
        await self.seconds(5)
        self.assertEqual(self.api.kicked, [picture])                     # 踢一次就好

    async def test_stop_by_hand_does_not_start_again(self):
        f = await self.user()
        phone = Phone(self, f)
        await self.seconds(8)
        self.assertEqual((await f.post('/api/me/live', do='stop'))[1]['state'], 'ready')
        await self.seconds(30)
        self.assertEqual(self.channel(f)['air'], 'off')
        phone.vanish()
        await self.seconds(3)
        phone.connect()
        await self.seconds(8)
        self.assertEqual(self.channel(f)['air'], 'on')

    async def test_stop_while_signal_is_lost(self):
        f = await self.user()
        phone = Phone(self, f)
        await self.seconds(8)
        phone.kbps = 0
        await self.seconds(10)
        phone.vanish()
        await self.seconds(2)
        await f.post('/api/me/live', do='stop')
        phone.kbps = 5000
        phone.connect()                                                  # 訊號回來了，手機自己連上：不能又播出去
        await self.seconds(20)
        self.assertEqual(self.channel(f)['air'], 'off')

    async def test_wrong_format(self):
        f = await self.user()
        Phone(self, f, tracks={'H265': (1920, 1080), 'MPEG-4 Audio': None})
        await self.seconds(10)
        self.assertEqual(self.channel(f)['air'], 'off')
        s = (await f.get('/api/me/state'))[1]
        self.assertEqual((s['phone']['ok'], s['phone']['wrong'], s['phone']['tracks'], s['phone']['nets']), (False, 'codec', ['H265', 'MPEG-4 Audio'], None))
        self.assertEqual((await f.post('/api/me/live', do='start'))[1]['error'], 'format')

    async def test_no_sound(self):
        f = await self.user()
        Phone(self, f, tracks={'H264': (1920, 1080)})
        await self.seconds(10)
        p = (await f.get('/api/me/state'))[1]['phone']
        self.assertEqual((self.channel(f)['air'], p['ok'], p['wrong']), ('off', False, 'mute'))

    async def test_quota(self):
        f = await self.user()
        await self.admin('quota', who=f.uid, gb=1)
        self.store.core.run('INSERT INTO usage_daily VALUES(?,?,?,?)', f.uid, time.strftime('%Y-%m-05', time.gmtime(self.clock)), 10 ** 9, 0)
        Phone(self, f)
        await self.seconds(8)
        self.assertEqual(self.channel(f)['air'], 'off')
        self.assertEqual((await f.get('/api/me/state'))[1]['block'], 'quota')
        await self.until(lambda: f'action: publish, path: live/{f.code}' not in self.config())          # 手機推不上來，不再用掉流量
        await self.admin('quota', who=f.uid, gb=300)
        await self.seconds(8)
        await self.until(lambda: f'action: publish, path: live/{f.code}' in self.config())

    async def test_quota_lets_this_show_finish(self):
        f = await self.user()
        Phone(self, f)
        await self.seconds(8)
        await self.admin('quota', who=f.uid, gb=1)
        self.store.core.run('INSERT INTO usage_daily VALUES(?,?,?,?)', f.uid, time.strftime('%Y-%m-05', time.gmtime(self.clock)), 10 ** 9, 0)
        await self.seconds(20)
        self.assertEqual(self.channel(f)['air'], 'on')

    async def test_too_fast_is_kicked(self):
        f = await self.user()
        phone = Phone(self, f, kbps=15000)
        await self.seconds(75)
        self.assertIn(phone.id, [c.id for c in self.api.kicked])
        events = [e['kind'] for e in (await f.get('/api/me/state'))[1]['events']]
        self.assertIn('toofast', events)

    async def test_a_late_picture_makes_the_phone_connect_again(self):
        f = await self.user()
        phone, other = Phone(self, f), Phone(self, await self.user('ben'))
        await self.seconds(10)
        phone.rtt, phone.kbps = 12400.0, 900
        await self.seconds(3)
        self.assertFalse(self.api.kicked)
        await self.seconds(2)
        self.assertEqual([c.id for c in self.api.kicked], [phone.id])    # 只踢那一支
        phone.vanish()
        await self.seconds(150)
        s = (await f.get('/api/me/state'))[1]
        self.assertEqual((s['state'], s['air']), ('lost', 'on'))         # 不是按停止，不會 2 分鐘就下播
        phone.rtt, phone.kbps = 40.0, 5000
        phone.connect()
        await self.seconds(10)
        s = (await f.get('/api/me/state'))[1]
        self.assertEqual((s['state'], [e['kind'] for e in s['events'][:2]], s['events'][0]['info']), ('ok', ['late', 'weak'], {'secs': 12}))
        self.assertEqual((self.engine.live(self.channel(f)).how, len(self.api.kicked)), ('lost', 1))
        self.assertIn(other, self.phones)

    async def test_pause_everything(self):
        f = await self.user()
        Phone(self, f)
        await self.seconds(8)
        self.assertEqual((await self.admin('pause', on=True))[0], 200)
        await self.seconds(3)
        self.assertNotIn(f.code, self.config())
        self.assertEqual(self.channel(f)['air'], 'off')
        self.assertEqual((await self.admin('pause', on=False))[0], 200)
        self.assertIn(f.code, self.config())
        self.assertNotIn('forward', self.config())

    async def test_stop_one_person(self):
        amy, bob = await self.user('amy'), await self.user('bob')
        phone, _ = Phone(self, amy), Phone(self, bob)
        await self.seconds(8)
        self.assertEqual((await self.admin('bar', who=amy.uid, reason=' 請先\n跟我聯絡 '))[0], 200)
        await self.seconds(3)
        self.assertEqual((amy.code in self.config(), bob.code in self.config()), (False, True))         # 只有這一位連不上
        self.assertEqual((self.channel(amy)['air'], self.channel(bob)['air']), ('off', 'on'))
        s = (await amy.get('/api/me/state'))[1]
        self.assertEqual((s['block'], s['reason'], s['events'][0]['info']), ('barred', '請先 跟我聯絡', {'by': 'paused'}))
        phone.vanish()
        for do in 'start', 'trial':
            self.assertEqual((await amy.post('/api/me/live', do=do))[1]['error'], 'barred', do)
        self.assertEqual((await amy.post('/api/me/settings', auto=False))[0], 200)                       # 還是可以改設定
        self.assertEqual((await amy.post('/api/me/device', label='新手機'))[0], 200)
        self.assertNotIn(amy.code, self.config())
        self.assertEqual((await self.admin('approve', who=amy.uid))[0], 200)
        await self.until(lambda: amy.code in self.config())
        await self.seconds(1)
        s = (await amy.get('/api/me/state'))[1]
        self.assertEqual((s['block'], s['reason'], s['tried']), (None, '', True))                        # 什麼都還在，不用重新試播
        for path, who in ('approve', amy.uid), ('approve', bob.uid), ('bar', 99):
            self.assertEqual((await self.admin(path, who=who))[0], 404, path)

    async def test_stop_one_person_whose_obs_goes_to_twitch(self):
        f = await self.user()
        o = await self.computer(f)
        Phone(self, f)
        await self.seconds(8)
        self.assertEqual((await f.post('/api/me/live', do='start'))[0], 200)
        await self.admin('bar', who=f.uid)
        await self.seconds(3)
        s = (await f.get('/api/me/state'))[1]
        self.assertEqual((s['air'], s['block'], s['reason'], o.streaming, f.code in self.config()), ('on', 'barred', '', True, False))       # OBS 自己送的停不掉，但是要說

    async def test_computer_died(self):
        f = await self.user()
        self.assertEqual((await f.post('/api/me/settings', mode='obs'))[0], 200)
        Phone(self, f)
        await self.seconds(10)
        self.assertEqual(self.channel(f)['air'], 'off')                  # 有電腦的人：手機按開始不會自動播出
        self.assertEqual((await f.post('/api/me/live', do='solo'))[0], 200)
        ch = self.channel(f)
        self.assertEqual((ch['air'], ch['mode']), ('on', 'relay'))
        self.assertFalse(self.api.kicked)

    async def test_mediamtx_restart_is_not_a_stop(self):
        f = await self.user()
        phone = Phone(self, f)
        await self.seconds(8)
        self.api.up = False
        for _ in range(6):
            self.clock += 1
            with self.assertRaises(ConnectionError):
                await self.engine.sample()
        self.api.up = True
        phone.vanish()
        await self.seconds(1)
        self.assertEqual(self.engine.live(self.channel(f)).how, 'lost')
        await self.seconds(200)
        self.assertEqual(self.channel(f)['air'], 'on')                   # 不是按停止，不會 2 分鐘就下播


if __name__ == '__main__':
    unittest.main()

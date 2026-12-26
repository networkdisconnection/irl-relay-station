"""自己的「馬上回來」圖片：從上傳到寫進設定檔。做影片的 scripts/cards.sh 用假的代替，播影片的 MediaMTX 是真的。"""
import asyncio
import gzip
import io
from pathlib import Path

from support import Maker, Phone, World, unittest

from relay.cards import BYTES, unpack

PIXELS = bytes(BYTES)
WIDE, TALL = map(Maker.ready, ('landscape', 'portrait'))


class Cards(World):
    async def upload(self, f, shape='landscape', data=PIXELS):
        async with self.http.post(f'http://127.0.0.1:{self.port}/api/me/card?shape={shape}', data=io.BytesIO(data), headers={
                'Host': f.host, 'Origin': f.origin, 'X-CSRF': f.csrf, 'Cookie': f'__Host-sid={f.cookie}'}) as r:
            return r.status, (await r.json()).get('error')

    def used(self, f):
        """設定檔裡，這個人用的是哪一支影片。"""
        [line] = [x for x in self.path_config(f'out/{f.code}').splitlines() if 'alwaysAvailableFile' in x]
        return line.split()[1]

    async def test_own_picture(self):
        maker, amy, bob = Maker(self), await self.user('amy'), await self.user('bob')
        await self.applier.apply()
        self.assertEqual((self.used(amy), (await amy.me())['own']), ('/cards/offline-landscape.mp4', None))
        self.assertEqual(await self.upload(amy, 'portrait', gzip.compress(PIXELS)), (200, None))
        self.assertEqual((maker.asked, maker.last), ([(1080, 1920)], PIXELS))
        self.assertEqual([p.name for p in maker.dir.iterdir()], ['ask'])               # 用完就刪，那裡只有 16 MB
        await self.applier.apply()
        file, own = Path(self.used(amy)), (await amy.me())['own']
        self.assertEqual((own['shape'], file.stem, file.read_bytes()), ('portrait', own['name'], TALL))
        self.assertEqual(self.used(bob), '/cards/offline-landscape.mp4')
        self.assertEqual(await amy.get('/api/me/card'), (200, 'small'))
        self.assertEqual((await bob.get('/api/me/card'))[0], 404)                      # 看不到別人的

        # 換一張，再改回內建的。舊的影片要等新的設定生效一陣子之後才刪
        self.assertEqual(await self.upload(amy), (200, None))
        await self.applier.apply()
        second = Path(self.used(amy))
        self.assertEqual((file.exists(), second.read_bytes()), (True, WIDE))
        self.assertEqual((await amy.post('/api/me/settings', card='portrait'))[0], 200)
        await self.applier.apply()
        self.assertEqual((self.used(amy), (await amy.me())['own'], (await amy.get('/api/me/card'))[0]), ('/cards/offline-portrait.mp4', None, 404))
        self.applier.tidy()
        self.assertTrue(file.exists() and second.exists())
        self.applier.cards.SPARE = 0
        self.applier.ok = False                                                       # 新的設定還沒生效，MediaMTX 可能還在讀舊的
        self.applier.tidy()
        self.assertTrue(file.exists() and second.exists())
        self.applier.ok = True
        self.applier.tidy()
        self.assertFalse(file.exists() or second.exists())

    async def test_not_while_live(self):
        """換圖片會讓送到 Twitch 的連線重來，所以直播中不行。做到一半才開播也不行。"""
        maker, f = Maker(self), await self.user()
        self.engine.set(f.uid, air='on')
        self.assertEqual(await self.upload(f), (409, 'onair'))
        self.assertFalse(maker.asked)
        self.engine.set(f.uid, air='off')

        def late(shape):
            self.engine.set(f.uid, air='on')
            return maker.ready(shape)
        maker.make = late
        self.assertEqual(await self.upload(f), (409, 'onair'))
        self.assertIsNone((await f.me())['own'])

    async def test_nothing_changes_when_it_fails(self):
        f = await self.user()
        self.assertEqual(await self.upload(f), (503, 'nocard'))                        # 做圖片的程式沒有在跑
        maker = Maker(self)
        self.assertEqual(await self.upload(f), (200, None))
        own = (await f.me())['own']
        for wrong in (lambda shape: None,                                             # 做不出來
                      lambda shape: maker.ready(shape)[:20000],                             # 檔案不完整：MediaMTX 會整個結束
                      lambda shape: TALL):                               # 不是要的大小
            maker.make = wrong
            self.assertEqual(await self.upload(f), (503, 'nocard'))
        self.applier.cards.WAIT = .3
        maker.make = lambda shape: b''                                                # 一直沒有交
        self.assertEqual(await self.upload(f), (503, 'nocard'))
        self.assertEqual([p.name for p in maker.dir.iterdir()], ['ask'])
        maker.make = maker.ready
        for data in b'', PIXELS[1:], PIXELS + b'x', gzip.compress(PIXELS)[:-2000], gzip.compress(PIXELS + b'x'), b'\x1f\x8b' + PIXELS[:-2]:
            self.assertEqual(await self.upload(f, data=data), (400, 'picture'))
        self.assertEqual(await self.upload(f, data=PIXELS * 2), (413, 'picture'))
        self.assertEqual(await self.upload(f, 'square'), (400, 'value'))
        self.assertEqual((await f.me())['own'], own)

    async def test_two_at_once(self):
        maker, amy, bob = Maker(self), await self.user('amy'), await self.user('bob')
        self.assertEqual(await asyncio.gather(self.upload(amy), self.upload(bob, 'portrait')), [(200, None)] * 2)
        self.assertEqual(len(maker.asked), 2)
        self.assertEqual(sorted(await asyncio.gather(self.upload(amy), self.upload(amy))), [(200, None), (503, 'nocard')])      # 同一個人一次一張
        await self.applier.apply()
        self.assertEqual([Path(self.used(f)).read_bytes() for f in (amy, bob)], [WIDE, TALL])

    async def test_missing_files_come_back(self):
        """影片不見了，MediaMTX 下次要播的時候會整個結束，所以要補回去。還原備份到新機器時也是這樣放好的。"""
        Maker(self)
        amy, bob = await self.user('amy'), await self.user('bob')
        self.assertEqual([await self.upload(f) for f in (amy, bob)], [(200, None)] * 2)
        await self.applier.apply()
        file = Path(self.used(amy))
        file.unlink()
        self.applier.tidy()
        self.assertEqual(file.read_bytes(), WIDE)
        for x in file.parent.iterdir():
            x.unlink()
        file.parent.rmdir()
        self.applier.write(self.applier.next_version())
        self.assertEqual(file.read_bytes(), WIDE)
        # 一個人的資料壞了：他先用內建的畫面，別人的照常
        file.unlink()
        self.store.user(amy.uid).run("DELETE FROM settings WHERE k='card.mp4'")
        await self.applier.apply()
        self.assertEqual(self.used(amy), '/cards/offline-landscape.mp4')
        self.assertTrue(Path(self.used(bob)).exists())
        self.assertTrue([x for x in self.logged if '自己的圖片沒有放好' in x])

    async def test_deleted_user_leaves_nothing(self):
        Maker(self)
        f = await self.user()
        self.assertEqual(await self.upload(f), (200, None))
        await self.applier.apply()
        file = Path(self.used(f))
        await self.admin('disable', who=f.uid)
        self.applier.cards.SPARE = 0
        self.applier.tidy()
        self.assertTrue(file.exists())                   # 只是停用：恢復之後還要用
        self.assertEqual((await self.admin('delete', who=f.uid))[0], 200)
        await self.applier.apply()
        self.applier.tidy()
        self.assertFalse(file.exists())

    async def test_the_picture_goes_to_twitch(self):
        """手機斷線時送到 Twitch 的，就是自己的這一張。"""
        Maker(self)
        f = await self.user()
        self.assertEqual(await self.upload(f), (200, None))
        Phone(self, f)
        await self.seconds(12)
        self.assertEqual(self.channel(f)['air'], 'on')
        text = self.path_config(f'out/{f.code}')
        self.assertIn('forward:', text)
        self.assertIn(f"/{(await f.me())['own']['name']}.mp4", text)

    async def test_nothing_to_tidy(self):
        """剛裝好：還沒有設定檔，也沒有人換過圖片。"""
        (self.conf.mtx / 'mediamtx.yml').unlink(missing_ok=True)
        self.applier.ok = None
        self.applier.tidy()
        await self.applier.apply()
        self.applier.tidy()
        self.assertFalse((self.conf.mtx / 'cards').exists())

    def test_unpack(self):
        self.assertEqual(unpack(PIXELS), PIXELS)
        self.assertEqual(unpack(gzip.compress(PIXELS)), PIXELS)
        self.assertIsNone(unpack(gzip.compress(bytes(200 << 20))))                      # 200 KB 解開是 200 MB：只會解到剛好的長度


if __name__ == '__main__':
    unittest.main()

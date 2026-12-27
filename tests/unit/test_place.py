"""定位、天氣、浮層、聊天室。"""
import asyncio
import base64
import json
import math
import struct
import unittest
from unittest import mock
from urllib.parse import unquote

import aiohttp
from aiohttp import web
from support import Browser, Phone, World
from relay import devices
from relay.chat import Room, event, parse
from relay.place import mainland

HOME = (25.0478, 121.5170)       # 台北車站，公開的地標


def step(spot, meters, to=90):
    """往某個方向走幾公尺。"""
    return (spot[0] + meters * math.cos(math.radians(to)) / 111195, spot[1] + meters * math.sin(math.radians(to)) / 111195 / math.cos(math.radians(spot[0])))


class Outline(unittest.TestCase):
    INSIDE = {'北京': (39.904, 116.407), '上海': (31.23, 121.47), '深圳': (22.543, 114.057), '羅湖': (22.536, 114.118), '蛇口': (22.48, 113.915), '廣州': (23.13, 113.26),
              '拱北': (22.222, 113.549), '橫琴': (22.13, 113.52), '廈門': (24.48, 118.09), '三亞': (18.25, 109.51), '烏魯木齊': (43.8, 87.6), '拉薩': (29.65, 91.1), '哈爾濱': (45.8, 126.5)}
    OUTSIDE = {'中環': (22.28, 114.158), '上水': (22.501, 114.128), '東涌': (22.289, 113.944), '澳門': (22.197, 113.545), '台北': HOME, '金門': (24.43, 118.32), '馬祖': (26.155, 119.93),
               '澎湖': (23.57, 119.58), '河內': (21.03, 105.85), '曼谷': (13.75, 100.5), '首爾': (37.57, 126.98), '東京': (35.68, 139.7), '新加坡': (1.3, 103.8), '倫敦': (51.5, -0.1)}

    def test_known_cities(self):
        self.assertEqual([k for k, v in self.INSIDE.items() if not mainland(*v)], [])
        self.assertEqual([k for k, v in self.OUTSIDE.items() if mainland(*v)], [])


class Located(World):
    async def linked(self):
        f = await self.user()
        f.loc = (await f.post('/api/me/loc', label='手機'))[1]
        return f

    async def send(self, f, spot, acc=5, user=None, secret=None, **more):
        auth = aiohttp.BasicAuth(user or f.loc['user'], secret or f.loc['pass'])
        async with self.http.post(f'http://127.0.0.1:{self.port}/loc', auth=auth, headers={'Host': 'live.irl.test'},
                                  json={'_type': 'location', 'lat': spot[0], 'lon': spot[1], 'acc': acc, 'tst': int(self.clock), **more}) as r:
            return r.status

    async def walk(self, f, spot, meters, kmh=5, every=15):
        for _ in range(round(abs(meters / (kmh / 3.6 * every)))):
            self.clock += every
            spot = step(spot, kmh / 3.6 * every)
            await self.send(f, spot)
        return spot

    async def items(self, f):
        return {i['name']: i['data'] for i in (await f.get('/api/me/features'))[1]['items']}

    async def on(self, f, **features):
        for name, opt in features.items():
            self.assertEqual((await f.post('/api/me/feature', name=name, on=True, opt=opt))[0], 200)

    async def test_link(self):
        f = await self.linked()
        d = json.loads(base64.b64decode(unquote(f.loc['link'].removeprefix('owntracks:///config?inline='))))
        self.assertEqual((d['_type'], d['mode'], d['url'], d['auth']), ('configuration', 3, 'https://live.irl.test/loc', True))
        self.assertEqual(await self.send(f, HOME), 200)
        self.assertEqual(await self.send(f, HOME, secret='x' * 32), 401)
        self.assertEqual(await self.send(f, HOME, user='gxxxxxxx'), 401)
        self.assertEqual(await self.send(f, HOME, secret=f.secret), 401)            # 推流碼不能拿來送位置
        self.assertEqual((await Browser(self).get('/loc'))[0], 404)                 # 只能寫，不能讀

    async def test_distance(self):
        f = await self.linked()
        await self.on(f, speed={})
        await self.send(f, HOME)
        spot = await self.walk(f, HOME, 1000)
        speed = (await self.items(f))['speed']
        self.assertAlmostEqual(speed['km'], 1, delta=.05)
        self.assertAlmostEqual(speed['kmh'], 5, delta=.5)
        for i in range(40):                                              # 站著不動，定位會飄
            self.clock += 15
            await self.send(f, step(spot, 7, i * 77), acc=8)
        after = (await self.items(f))['speed']
        self.assertAlmostEqual(after['km'], speed['km'], delta=.03)
        self.assertLess(after['kmh'], 1)
        self.clock += 331
        self.assertNotIn('speed', await self.items(f))                   # 太久沒更新，不留一個凍住的數字

    async def test_distance_of_this_show_starts_from_zero(self):
        f = await self.linked()
        await self.on(f, speed={'reset': 'live'})
        await self.send(f, HOME)
        spot = await self.walk(f, HOME, 500)
        self.assertGreater((await self.items(f))['speed']['km'], .4)
        Phone(self, f)
        await self.seconds(8)
        await self.send(f, spot)
        self.assertEqual((await self.items(f))['speed']['km'], 0)

    async def test_old_and_strange_points(self):
        f = await self.linked()
        await self.on(f, speed={})
        await self.send(f, HOME)
        place = self.extras.places.of(f.uid)
        await self.send(f, step(HOME, 5000), tst=int(self.clock) - 100)              # 比最新的還舊
        await self.send(f, step(HOME, 5000), tst=int(self.clock) - 90000)            # 昨天排隊的
        self.assertEqual(place.last[1:], HOME)
        for bad in {'lat': 'x'}, {'lat': 91}, {'lon': None}, {'lat': True}, {'_type': 'transition'}, {'lat': 1e999}:
            self.clock += 15
            self.assertEqual(await self.send(f, HOME, **bad), 200)
        self.assertEqual(place.last[1:], HOME)
        self.clock += 15
        await self.send(f, step(HOME, 30000))                            # 跳很遠：不算距離
        self.assertEqual(place.day_m, 0)

    async def test_map_hides_home_and_waits(self):
        f = await self.linked()
        await self.on(f, map={'delay': 10, 'hide': 500})
        await self.send(f, HOME)                                         # 開始分享的地方＝第一個隱私區
        self.assertTrue((await f.get('/api/me/features'))[1]['loc']['home'])
        spot = await self.walk(f, HOME, 900)
        self.assertNotIn('map', await self.items(f))                     # 還不到 10 分鐘前
        self.clock += 600
        await self.send(f, spot)
        m = (await self.items(f))['map']
        points = [p for part in m['track'] for p in part] + [[m['lon'], m['lat']]]
        far = [math.dist(((lat - HOME[0]) * 111195, (lon - HOME[1]) * 111195 * math.cos(math.radians(HOME[0]))), (0, 0)) for lon, lat in points]
        self.assertGreater(min(far), 290)                                # 圓心偏 100 到 200 公尺，半徑 500
        await self.walk(f, spot, 900, kmh=-5)                            # 走回家：進了隱私區就整個不見
        self.clock += 600
        await self.send(f, HOME)
        self.assertNotIn('map', await self.items(f))

    async def test_mainland_points_are_dropped(self):
        f = await self.linked()
        await self.on(f, speed={}, map={'delay': 0, 'hide': 0})
        await self.send(f, HOME)
        await self.walk(f, HOME, 200)
        self.clock += 15
        await self.send(f, (31.23, 121.47))
        place = self.extras.places.of(f.uid)
        self.assertEqual((len(place.points), place.last), (0, None))
        self.assertTrue((await f.get('/api/me/features'))[1]['loc']['china'])
        self.assertFalse({'speed', 'map'} & set(await self.items(f)))

    async def test_china_setting(self):
        f = await self.linked()
        await self.send(f, HOME)
        self.assertEqual((await f.post('/api/me/settings', china=True))[0], 200)
        self.assertIsNone(self.extras.places.of(f.uid).last)
        self.clock += 15
        await self.send(f, HOME)
        self.assertIsNone(self.extras.places.of(f.uid).last)
        self.assertEqual((await f.post('/api/me/loc'))[1]['error'], 'china')

    async def test_stop_sharing(self):
        f = await self.linked()
        await self.on(f, speed={}, map={'delay': 0, 'hide': 0})
        await self.send(f, HOME)
        await self.walk(f, HOME, 100)
        self.assertEqual((await f.post('/api/me/share', on=False))[0], 200)
        self.assertFalse({'speed', 'map'} & set(await self.items(f)))
        self.clock += 15
        await self.send(f, HOME)                                         # 手機還在送，但不收
        self.assertIsNone(self.extras.places.of(f.uid).last)
        await f.post('/api/me/share', on=True)
        self.clock += 15
        await self.send(f, HOME)
        self.assertIsNotNone(self.extras.places.of(f.uid).last)
        await f.post('/api/me/revoke', name=f.loc['name'])
        self.assertIsNone(self.extras.places.of(f.uid).last)
        self.assertEqual(await self.send(f, HOME), 401)

    async def test_only_sixty_minutes(self):
        f = await self.linked()
        await self.send(f, HOME)
        await self.walk(f, HOME, 100)
        self.clock += 3700
        self.extras.places.trim()
        place = self.extras.places.of(f.uid)
        self.assertEqual((len(place.points), place.last, place._anchor), (0, None, None))

    async def test_11_no_coordinates_anywhere(self):
        f = await self.linked()
        await self.on(f, speed={}, weather={'by': 'phone'})
        spot = (24.98765, 121.45678)
        await self.send(f, spot)
        await self.walk(f, spot, 200)
        f.seen.clear()
        for path in '/api/me', '/api/me/state', '/api/me/keys', '/api/me/features':
            await f.get(path)
        admin = Browser(self, port=self.ctl_port)
        await admin.get('/api/state')
        self.store.core.run('PRAGMA wal_checkpoint(TRUNCATE)')
        self.store.user(f.uid).run('PRAGMA wal_checkpoint(TRUNCATE)')
        text = '\n'.join(t for _, t in f.seen + admin.seen) + '\n'.join(self.logged)
        disk = b''.join(p.read_bytes() for p in self.conf.db.iterdir())
        for part in '24.98', '121.45', '121.46':
            self.assertNotIn(part, text)
            self.assertNotIn(part.encode(), disk)

    async def test_2_each_overlay_shows_one_user(self):
        a, b = await self.linked(), await self.user('bob', key='live_bobbobbobbob')
        await self.on(a, text={'text': 'amy 的台北散步'}, speed={})
        await self.on(b, text={'text': 'bob'})
        await self.send(a, HOME)
        ws = await self.door('/ws/o', (await b.post('/api/me/overlay'))[1]['url'].split('#')[1])
        d = await ws.receive_json(timeout=5)
        self.assertEqual([i['data'] for i in d['items'] if i['name'] == 'text'], [{'text': 'bob'}])
        self.assertNotIn('speed', [i['name'] for i in d['items']])


class Overlays(World):
    async def test_changes_show_up_at_once(self):
        f = await self.user()
        url = (await f.post('/api/me/overlay'))[1]['url']
        self.assertTrue(url.startswith('https://live.irl.test/o#'))
        ws = await self.door('/ws/o', url.split('#')[1])
        first = await ws.receive_json(timeout=5)
        self.assertEqual([i['name'] for i in first['items']], ['clock', 'screen'])                  # 天氣還沒查到就不畫
        evil = '<img src=x onerror=alert(1)>'
        self.assertEqual((await f.post('/api/me/feature', name='text', on=True, at='tr', opt={'text': evil}))[0], 200)
        items = {i['name']: i for i in (await ws.receive_json(timeout=2))['items']}
        self.assertEqual((items['text']['at'], items['text']['data']['text']), ('tr', evil))
        await f.post('/api/me/feature', name='text', on=False)
        self.assertNotIn('text', [i['name'] for i in (await ws.receive_json(timeout=2))['items']])

    async def test_says_something_even_when_nothing_changes(self):
        f = await self.user()
        with mock.patch.object(devices, 'BEAT', .1):                     # 不然那一頁分不出「沒變」和「斷線了」
            ws = await self.door('/ws/o', (await f.post('/api/me/overlay'))[1]['url'].split('#')[1])
            a, b = await ws.receive_json(timeout=5), await ws.receive_json(timeout=5)
        self.assertEqual(a['items'], b['items'])

    async def test_polling_when_websocket_is_blocked(self):
        f = await self.user()
        code = (await f.post('/api/me/overlay'))[1]['url'].split('#')[1]
        status, d = await Browser(self).post('/api/o', code=code)
        self.assertEqual((status, d['t']), (200, 'o'))
        for bad in 'x' * 32, f.secret, None:
            self.assertEqual((await Browser(self).post('/api/o', code=bad))[0], 401)
        self.assertEqual((await Browser(self, origin='https://live.irl.test').call('POST', '/api/o', {'code': code}, Origin='https://evil.test'))[0], 403)

    async def test_map_files_need_a_code(self):
        f = await self.user()
        code = (await f.post('/api/me/overlay'))[1]['url'].split('#')[1]
        tiles = self.root / 'tiles'
        tiles.mkdir()
        head = b'PMTiles\x03' + bytes(94) + struct.pack('<4i', 1192500000, 218500000, 1220500000, 253500000)
        (tiles / 'taiwan.pmtiles').write_bytes(head + bytes(range(118, 256)))
        (tiles / 'broken.pmtiles').write_bytes(head)                     # 只傳了一半的
        (tiles / 'Other Name.pmtiles').write_bytes(head + bytes(99))
        (tiles / 'other.txt').write_text('x')
        object.__setattr__(self.conf, 'tiles', tiles)

        async def ask(name, **headers):
            async with self.http.get(f'http://127.0.0.1:{self.port}/tiles/{name}', headers={'Host': 'live.irl.test', **headers}) as r:
                return r.status, await r.read()
        self.assertEqual(await ask('taiwan.pmtiles', **{'X-Code': code, 'Range': 'bytes=10-19'}), (206, bytes(10)))
        self.assertEqual(await ask('taiwan.pmtiles', **{'X-Code': code, 'Range': 'bytes=200-209'}), (206, bytes(range(200, 210))))
        status, found = await ask('', **{'X-Code': code})
        self.assertEqual((status, json.loads(found)), (200, [['taiwan.pmtiles', 119.25, 21.85, 122.05, 25.35]]))
        for wrong in {}, {'X-Code': f.secret}:
            self.assertEqual((await ask('', **wrong))[0], 401)
        self.assertEqual((await ask('taiwan.pmtiles', Range='bytes=10-19'))[0], 401)
        self.assertEqual((await ask('taiwan.pmtiles', **{'X-Code': f.secret, 'Range': 'bytes=10-19'}))[0], 401)
        for whole in {}, {'Range': 'bytes=0-'}, {'Range': 'bytes=-100'}, {'Range': 'bytes=0-4194304'}, {'Range': 'bytes=9-0'}, {'Range': 'bytes=0-9,20-29'}:
            self.assertEqual((await ask('taiwan.pmtiles', **{'X-Code': code, **whole}))[0], 416, whole)      # 不給整個檔
        for name in 'other.txt', 'osaka.pmtiles', 'Other%20Name.pmtiles', '..%2fdash.key', 'x':
            self.assertEqual((await ask(name, **{'X-Code': code, 'Range': 'bytes=0-9'}))[0], 404, name)

    async def test_status(self):
        f = await self.user()
        await f.post('/api/me/feature', name='status', on=True, opt={'show': 'both'})
        self.assertNotIn('status', [i['name'] for i in self.extras.overlay.picture(f.uid)['items']])
        Phone(self, f)
        await self.seconds(8)
        self.assertEqual([i['data'] for i in self.extras.overlay.picture(f.uid)['items'] if i['name'] == 'status'], [{'kbps': 5000, 'rtt': 40}])

    async def test_only_listed_values(self):
        f = await self.user()
        for bad in {'name': 'nope'}, {'name': ['x']}, {'name': 'weather', 'on': 1}, {'name': 'weather', 'at': 'middle'}, {'name': 'weather', 'opt': {'city': 'atlantis'}}, \
                {'name': 'weather', 'opt': {'x': 1}}, {'name': 'map', 'opt': {'hide': 100}}, {'name': 'map', 'opt': {'delay': False}}, {'name': 'text', 'opt': {'text': 'x' * 41}}, {'name': 'weather', 'opt': []}:
            self.assertIn((await f.post('/api/me/feature', **bad))[1].get('error'), ('value', 'text'), bad)

    async def test_overlay_page_has_its_own_policy(self):
        b = Browser(self)
        for path in '/o', '/agent':
            await b.get(path)
            self.assertIn("worker-src 'self'", b.headers['Content-Security-Policy'])
        await b.get('/')
        self.assertNotIn('worker-src', b.headers['Content-Security-Policy'])


class Outside(World):
    """會連到外面的三個服務，用假的代替。"""

    async def serve(self, handler):
        app = web.Application()
        app.router.add_get('/{x:.*}', handler)
        return f'http://127.0.0.1:{await self._listen(app)}/'

    async def settle(self):
        await asyncio.gather(*self.extras.weather._tasks)

    async def test_weather_is_shared_and_rounded(self):
        asked = []

        async def reply(request):
            asked.append(dict(request.query))
            return web.json_response({'current': {'temperature_2m': 24.3, 'weather_code': 2, 'is_day': 1}})
        w = self.extras.weather
        w.conf = type('C', (), {'weather_url': await self.serve(reply)})
        for lat in 25.0478, 25.0312, 25.01:                              # 同一格
            w.at(lat, 121.517)
        await self.settle()
        self.assertEqual([(q['latitude'], q['longitude']) for q in asked], [('25.0', '121.5')])
        self.assertEqual(w.at(25.04, 121.52), {'temp': 24.3, 'code': 2, 'day': True})
        self.clock += 599
        w.at(25.04, 121.52)
        await self.settle()
        self.assertEqual(len(asked), 1)
        self.clock += 2
        w.at(25.04, 121.52)
        await self.settle()
        self.assertEqual(len(asked), 2)

    async def test_weather_down(self):
        asked = []

        async def reply(request):
            asked.append(1)
            raise web.HTTPServiceUnavailable
        w = self.extras.weather
        w.conf = type('C', (), {'weather_url': await self.serve(reply)})
        for _ in range(10):
            self.assertIsNone(w.at(25.0, 121.5))
            await self.settle()
            self.clock += 10
        self.assertEqual(len(asked), 1)                                  # 失敗後 2 分鐘內不再試

    async def test_city_names_are_asked_slowly(self):
        asked = []

        async def reply(request):
            asked.append((dict(request.query), request.headers['User-Agent']))
            return web.json_response({'address': {'city': '臺北市', 'country': '臺灣'}})
        w = self.extras.weather
        w.conf = type('C', (), {'city_url': await self.serve(reply)})
        for i in range(30):
            w.city(25 + i / 100, 121.5, 'tw')
            await self.settle()
            self.clock += 1
        self.assertLessEqual(len(asked), 3)                              # 一分鐘最多 4 次
        self.assertEqual(w.city(25, 121.5, 'tw'), '臺北市')
        self.assertEqual((asked[0][0]['zoom'], asked[0][0]['accept-language'].split(',')[0]), ('12', 'zh-Hant'))
        self.assertNotIn('python', asked[0][1].lower())

    async def test_chat(self):
        said, rooms = [], []

        async def twitch(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            rooms.append(ws)
            async for m in ws:
                said.append(m.data)
                if m.data.startswith('JOIN'):
                    await ws.send_str('PING :tmi.twitch.tv\r\n:x.tmi.twitch.tv 353 justinfan1 = #amy_tw :x')
                    for i in range(120):
                        await ws.send_str(f'@badge-info=;display-name=小葵;color=#fff :kui!kui@kui.tmi.twitch.tv PRIVMSG #amy_tw :第 {i} 則')
            return ws
        f = await self.user()
        self.extras.chat.conf = type('C', (), {'chat_url': await self.serve(twitch)})
        self.extras.chat.tick()
        self.assertFalse(self.extras.chat._rooms)                        # 沒填頻道名稱，就不連
        self.assertEqual((await f.post('/api/me/settings', twitch='amy_tw'))[0], 200)
        self.assertEqual((await f.post('/api/me/settings', twitch='#a\r\nJOIN #b'))[1]['error'], 'value')
        self.extras.chat.tick()
        self.assertFalse(self.extras.chat._rooms)                        # 沒人在看、也沒在播
        ws, hello = await f.ws()
        self.assertEqual((hello['room'], hello['chat']), (True, []))
        self.extras.chat.tick()
        got = []
        while len(got) < 120:
            m = await ws.receive_json(timeout=5)
            got += m['lines'] if m['t'] == 'chat' else []
            if len(got) and got[-1]['text'] == '第 119 則':
                break
        self.assertEqual((got[-1]['who'], got[-1]['text']), ('小葵', '第 119 則'))
        self.assertIn('PONG :tmi.twitch.tv', said)
        self.assertIn('JOIN #amy_tw', said)
        self.assertFalse([s for s in said if s.startswith('PASS')])      # 匿名，不用任何密碼
        self.assertEqual(len((await f.get('/api/me/state'))[1]['chat']), 100)
        await ws.close()
        await asyncio.sleep(.05)
        for _ in range(121):
            self.extras.chat.tick()
        self.assertFalse(self.extras.chat._rooms)                        # 沒人看 10 分鐘後就離開

    async def test_alerts(self):
        """有人訂閱：聊天室多一行，浮層顯示 8 秒。一次只出現一則，後面的排隊。"""
        chat, f = self.extras.chat, await self.user()
        chat.SHOW = .3
        alert = lambda: next((i['data'] for i in self.extras.overlay.picture(f.uid)['items'] if i['name'] == 'alert'), None)  # noqa: E731
        ws, _ = await f.ws()
        room, tags = chat._rooms.setdefault(f.uid, Room('amy_tw')), 'room-id=1;msg-id'
        room.task = asyncio.ensure_future(asyncio.sleep(0))
        for line in (f'@display-name=Bob;login=bob;{tags}=resub;msg-param-cumulative-months=3 :tmi.twitch.tv USERNOTICE #amy_tw :加油',
                     f'@display-name=AnAnonymousGifter;login=ananonymousgifter;{tags}=subgift;msg-param-recipient-display-name=小葵 :tmi.twitch.tv USERNOTICE #amy_tw',
                     '@display-name=小葵;room-id=1;bits=50 :kui!kui@kui.tmi.twitch.tv PRIVMSG #amy_tw :Cheer50 早安'):
            await chat._heard(f.uid, room, None, line)
        got = []
        while len(got) < 3:
            m = await ws.receive_json(timeout=5)
            got += m['lines'] if m['t'] == 'chat' else []
        self.assertEqual([(x['kind'], x['who'], x['n'], x['text']) for x in got],
                         [('sub', 'Bob', 3, '加油'), ('gift', '', 1, ''), ('bits', '小葵', 50, 'Cheer50 早安')])
        self.assertIsNone(alert())                                       # 還沒打開這個功能
        self.assertEqual((await f.post('/api/me/feature', name='alert', on=True))[0], 200)
        seen = []
        for _ in range(150):
            one = alert()
            if one and (one['kind'], one['who'], one['to']) not in seen:
                seen.append((one['kind'], one['who'], one['to']))
            await asyncio.sleep(.02)
        self.assertEqual(seen, [('sub', 'Bob', ''), ('gift', '', '小葵'), ('bits', '小葵', '')])
        self.assertIsNone(alert())
        self.assertEqual((await f.post('/api/me/alert'))[0], 200)        # 送出測試通知
        self.assertEqual(alert()['kind'], 'test')
        for _ in range(50):
            chat.show(f.uid, {'kind': 'raid', 'n': 1})
        self.assertLessEqual(len(chat._shown[f.uid]), 20)                # 有人一直洗，也不會越積越多
        chat.forget(f.uid)
        self.assertIsNone(alert())

    async def test_orders(self):
        """聊天室指令：要先打開，只有頻道主和管理員有效，而且整則留言就是那個字。"""
        chat, f, room = self.extras.chat, await self.user(), Room('amy_tw')
        await f.post('/api/me/settings', twitch='amy_tw', auto=False)
        Phone(self, f)
        await self.seconds(8)

        async def says(text, **tags):
            tags = {'room-id': '1', 'user-id': '1', **{k.replace('_', '-'): v for k, v in tags.items()}}
            await chat._heard(f.uid, room, None, '@' + ';'.join(f'{k}={v}' for k, v in tags.items()) + f' :amy!amy@amy.tmi.twitch.tv PRIVMSG #amy_tw :{text}')
            for _ in range(5):
                await asyncio.sleep(.05)
            ch = self.engine.channel(f.uid)
            return ch['air'], ch['away']

        self.assertEqual(await says('!start'), ('off', 0))               # 沒有打開
        self.assertEqual((await f.post('/api/me/settings', orders='yes'))[0], 400)
        await f.post('/api/me/settings', orders=True)
        self.assertTrue((await f.get('/api/me'))[1]['settings']['orders'])
        self.assertEqual(await says('!start', user_id='2'), ('off', 0))  # 觀眾
        self.assertEqual(await says('!start', user_id='2', mod='1', source_room_id='9'), ('off', 0))       # 一起開聊天室時，別的頻道的管理員
        self.assertEqual(await says('please !start'), ('off', 0))
        self.assertEqual(await says('!start', user_id='2', mod='1'), ('on', 0))
        self.assertEqual(await says('！brb'), ('on', 1))                  # 中文輸入法的驚嘆號
        self.assertEqual(await says(' !BACK \U000e0000'), ('on', 0))     # 有的程式會在後面加看不見的字
        self.assertEqual(await says('!stop'), ('off', 0))
        await self.seconds(10)
        self.assertEqual(self.engine.channel(f.uid)['air'], 'off')       # 手機還在推，也不會自己又播出去
        rows = self.store.user(f.uid).all("SELECT kind, info FROM events WHERE info LIKE '%chat%' ORDER BY id")
        self.assertEqual([r['kind'] for r in rows], ['start', 'away', 'back', 'end'])

    async def test_order_that_cannot_be_done(self):
        chat, f = self.extras.chat, await self.user()
        await f.post('/api/me/settings', twitch='amy_tw', orders=True)
        await chat._heard(f.uid, Room('amy_tw'), None, '@room-id=1;user-id=1 :amy!amy@amy.tmi.twitch.tv PRIVMSG #amy_tw :!start')
        await asyncio.sleep(.1)
        r = self.store.user(f.uid).one("SELECT info FROM events WHERE kind='order'")
        self.assertEqual(json.loads(r['info']), {'word': '!start', 'why': 'nophone'})

    async def test_order_to_connect_again(self):
        """!f 和 !fix 是同一個指令。只用手機直播的話，畫面沒有經過 OBS，所以不做，並寫出原因。有 OBS 的在 test_obs.py。"""
        chat, f = self.extras.chat, await self.user()
        await f.post('/api/me/settings', twitch='amy_tw', orders=True)
        Phone(self, f)
        await self.seconds(8)
        for text in 'f', '!f 1', '!fixed', '!F', '！fix':
            await chat._heard(f.uid, Room('amy_tw'), None, f'@room-id=1;user-id=1 :amy!amy@amy.tmi.twitch.tv PRIVMSG #amy_tw :{text}')
        await asyncio.sleep(.1)
        rows = self.store.user(f.uid).all("SELECT info FROM events WHERE kind='order' ORDER BY id")
        self.assertEqual([json.loads(r['info']) for r in rows], [{'word': w, 'why': 'norewire'} for w in ('!f', '!fix')])
        self.assertEqual(self.api.kicked, [])

    async def test_listens_for_start_only_while_the_phone_is_on(self):
        chat, f = self.extras.chat, await self.user()
        await f.post('/api/me/settings', twitch='amy_tw', auto=False)
        phone = Phone(self, f)
        await self.seconds(8)
        chat.tick()
        self.assertFalse(chat._rooms)                                    # 沒有打開指令，也沒有人在看
        await f.post('/api/me/settings', orders=True)
        chat.tick()
        self.assertIn(f.uid, chat._rooms)
        phone.vanish()
        await self.seconds(8)
        for _ in range(chat.IDLE // 5 + 1):
            chat.tick()
        self.assertFalse(chat._rooms)

    def test_chat_lines(self):
        self.assertEqual(parse(':a!a@a.tmi.twitch.tv PRIVMSG #x :hi : there')[:3], ('PRIVMSG', 'a', 'hi : there'))
        self.assertEqual(parse('@display-name=;x=1 :a!a@a PRIVMSG #x :<b>\x07hi</b>'), ('PRIVMSG', 'a', '<b>hi</b>', {'display-name': '', 'x': '1'}))
        self.assertEqual(parse('@display-name=B\\sC :a!a@a PRIVMSG #x :\x01ACTION waves\x01')[:3], ('PRIVMSG', 'B C', 'waves'))
        self.assertEqual(parse('@login=amy;display-name= :tmi.twitch.tv USERNOTICE #x')[:3], ('USERNOTICE', 'amy', ''))
        self.assertEqual(parse(''), ('', '', '', {}))

    def test_events(self):
        """樣子照真的聊天室記下來的，名字是編的。"""
        room = 'room-id=1;'
        for tags, want in {
            'msg-id=sub;msg-param-cumulative-months=1;msg-param-sub-plan=1000': ('sub', 1),
            'msg-id=resub;msg-param-cumulative-months=14;msg-param-should-share-streak=1;msg-param-streak-months=3': ('sub', 14),
            'msg-id=primepaidupgrade;msg-param-sub-plan=1000': ('sub', 0),
            'msg-id=submysterygift;msg-param-mass-gift-count=5;msg-param-community-gift-id=77': ('gift', 5),
            'msg-id=subgift;msg-param-recipient-display-name=小葵;msg-param-community-gift-id=77': None,       # 上面那 5 份的其中一份
            'msg-id=subgift;msg-param-recipient-display-name=小葵': ('gift', 1),
            'msg-id=raid;msg-param-viewerCount=1234;msg-param-displayName=Bob': ('raid', 1234),
            'bits=100;badges=bits/1': ('bits', 100),
            'bits=;msg-id=highlighted-message': None,
            'msg-id=announcement': None,
            'source-room-id=2;msg-id=sub': None,                          # 一起開聊天室時，別的頻道的
            'source-room-id=1;msg-id=sub': ('sub', 0),
            'msg-id=raid;msg-param-viewerCount=-5': ('raid', 0),
        }.items():
            got = event(parse(f'@{room}{tags} :tmi.twitch.tv USERNOTICE #x')[3])
            self.assertEqual(got and (got['kind'], got['n']), want, tags)
        self.assertIsNone(event({}))


if __name__ == '__main__':
    unittest.main()

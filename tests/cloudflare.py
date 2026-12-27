"""從真的 Cloudflare 繞回來：登入、網頁檔案、即時更新、定位、地圖、上傳圖片，經過它之後還是跟程式想的一樣嗎。

fresh.sh 借一條臨時的 Tunnel（trycloudflare.com：不用帳號，網址是隨機的，關掉就沒了），再到 app 的容器裡跑這個。參數是邀請碼。
自己的網域和 Access 這裡沒有，裝的那天看 ctl status。
"""
import asyncio
import io
import ipaddress
import json
import os
import re
import socket
import sqlite3
import sys
import time

import aiohttp

from relay import cards, outside
from relay.conf import Conf
from relay.web import Files

conf = Conf.load()
SITE = f'https://{conf.live_host}'
LISTEN = 45
bad = 0


def check(name, ok, note=''):
    global bad
    bad += not ok
    print('   ', '✓' if ok else '✗', name, note, flush=True)


class Fixed(aiohttp.abc.AbstractResolver):
    """剛借到的網址，各處的 DNS 不一定都知道了。查到一次就一直用。"""

    def __init__(self, ip):
        self.ip = ip

    async def resolve(self, host, port=0, family=socket.AF_INET):
        return [{'hostname': host, 'host': self.ip, 'port': port, 'family': socket.AF_INET, 'proto': 0, 'flags': socket.AI_NUMERICHOST}]

    async def close(self):
        pass


class Line:
    """一條 WebSocket：一直收，記下每一則是什麼時候來的。"""

    def __init__(self, ws):
        self.ws, self.got, self.at = ws, [], []
        self.task = asyncio.ensure_future(self._read())

    async def _read(self):
        async for m in self.ws:
            if m.type == aiohttp.WSMsgType.TEXT:
                self.got.append(m.json())
                self.at.append(time.monotonic())

    def gap(self):
        return max((b - a for a, b in zip(self.at, self.at[1:])), default=999)

    async def until(self, fits, seconds=10):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if any(map(fits, self.got)):
                return True
            await asyncio.sleep(.02)
        return False


async def files(http):
    root = conf.web / 'site'
    async with http.get(SITE + '/') as r:
        base = re.search(r'/s/\w+/', await r.text())[0]                # 程式和樣式的網址裡有版本
    for path, name, keep in ('/', 'index.html', 'no-cache'), (base + 'app.js', 'app.js', 'immutable'), ('/sw.js', 'sw.js', 'no-cache'), ('/share.png', 'share.png', 'no-cache'):
        async with http.get(SITE + path) as r:
            data, h = await r.read(), r.headers
        sent = Files._bare(name, (root / name).read_bytes()).replace(b'//live.example.com/', f'//{conf.live_host}/'.encode())      # 註解不送出去，預覽圖的網址換成自己的
        same = data.replace(f'"{base}'.encode(), b'"/s/') == sent and keep in h.get('Cache-Control', '') and "default-src 'none'" in h.get('Content-Security-Policy', '')
        tag = h.get('ETag', '')
        async with http.get(SITE + path, headers={'If-None-Match': tag}) as r:
            check(f'{path}：內容沒被改過；沒有變的時候不重送', same and r.status == 304,
                  f'ETag {tag[:3]}…，{h.get("Content-Encoding", "沒壓縮")}，第二次 {r.status}')


async def main(code):
    ips = set()
    for _ in range(40):
        ips = ips or await asyncio.to_thread(outside.addresses, conf.live_host)
        status, _, text = await asyncio.to_thread(outside.ask, conf.live_host, '/healthz')
        if ips and status == 200:
            break
        await asyncio.sleep(3)
    check('從外面打得開（ctl status 用的就是這個）', status == 200 and '"irl"' in text, status or text)

    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(resolver=Fixed(min(ips))), headers={'Origin': SITE}, timeout=aiohttp.ClientTimeout(total=20)) as http:
        async with http.post(SITE + '/api/accept', json={'code': code, 'login': 'xiaoyun', 'password': 'correct horse battery', 'agree': True}) as r:
            check('接受邀請，拿到登入狀態', r.status == 200 and r.headers.get('Set-Cookie', '').startswith('__Host-sid='), r.status)
        async with http.get(SITE + '/api/me') as r:
            http.headers['X-CSRF'] = (await r.json())['csrf']

        async def me(path, **data):
            async with http.post(f'{SITE}/api/me/{path}', json=data) as r:
                return await r.json()

        await files(http)

        pc, loc = await me('obs', label='電腦'), await me('loc')
        state, picture, agent = [Line(await http.ws_connect(SITE.replace('https', 'wss') + p)) for p in ('/ws', '/ws/o', '/ws/agent')]
        overlay = pc['overlay'].split('#')[1]
        await picture.ws.send_json({'code': overlay})
        await agent.ws.send_json({'code': pc['agent'].split('#')[1]})
        check('儀表板、浮層、控制頁的連線都通', all([await line.until(lambda m: True) for line in (state, picture, agent)]))

        place = {'_type': 'location', 'lat': 25.0339, 'lon': 121.5645, 'acc': 10, 'tst': int(time.time()), 'vel': 0, 'batt': 80}
        async with http.post(SITE + '/loc', json=place, headers={'Authorization': aiohttp.encode_basic_auth(loc['user'], loc['pass'])}) as r:
            status = r.status, await r.json()
        async with http.get(SITE + '/api/me/features') as r:
            secs = (await r.json())['loc']['secs']
        check('手機定位送得進來', status == (200, []) and secs is not None, status)

        t = time.monotonic()          # 最大、最難壓的一張：上傳 3 MB，再等它做好
        async with http.post(SITE + '/api/me/card?shape=landscape', data=io.BytesIO(os.urandom(cards.BYTES)), timeout=aiohttp.ClientTimeout(total=95)) as r:
            status = r.status, await r.text()
        async with http.get(SITE + '/api/me/card') as r:
            small = r.status, r.headers.get('Content-Type'), r.headers.get('Cache-Control'), (await r.read())[:3]
        check('換上自己的「馬上回來」圖片', status[0] == 200 and small == (200, 'image/jpeg', 'no-store', b'\xff\xd8\xff'), f'{time.monotonic() - t:.0f} 秒　{status if status[0] != 200 else ""}')

        part = (conf.tiles / 'taiwan.pmtiles').read_bytes()[1_000_000:1_001_000]
        async with http.get(SITE + '/tiles/taiwan.pmtiles', headers={'Range': 'bytes=1000000-1000999', 'X-Code': overlay}) as r:
            check('地圖資料可以只拿一小段', (r.status, await r.read()) == (206, part), r.status)

        t = time.monotonic()
        await agent.ws.send_json({'scenes': []})
        ok = await agent.until(lambda m: m.get('t') == 'ok')
        check('控制頁來回', ok, f'{(time.monotonic() - t) * 1000:.0f} 毫秒')
        await asyncio.sleep(LISTEN)
        check(f'{LISTEN} 秒之後三條都還在，狀態一直有來', not any(line.task.done() for line in (state, picture, agent)) and state.gap() < 5 and picture.gap() < 20,
              f'最久隔 {state.gap():.1f} 秒')
        for line in state, picture, agent:
            await line.ws.close()

    net = sqlite3.connect(f'file:{conf.db}/core.db?mode=ro', uri=True).execute("SELECT net FROM audit_log WHERE action='login' ORDER BY id DESC LIMIT 1").fetchone()[0]
    check('登入紀錄的網段是真正的來源，不是 Tunnel 的容器', ipaddress.ip_network(net.split()[-1]).is_global, '也有國家' if ' ' in net else '沒有國家')
    print('   ', json.dumps({'收到的狀態': len(state.got), '浮層': len(picture.got)}, ensure_ascii=False))
    sys.exit(bad)


asyncio.run(main(sys.argv[1]))

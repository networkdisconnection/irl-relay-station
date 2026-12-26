"""對外收 UDP 的程式（bond、roam）共用的測試工具：把它跑起來、送封包和收封包，還有兩端都用真的 MediaMTX。"""
import asyncio
import contextlib
import json
import logging
import random
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import aiohttp

from relay.conf import Conf

HERE = '127.0.0.1'


@contextlib.contextmanager
def later(module, clock):
    """把時鐘撥快。收封包的時間是在 door.py 看的，所以兩邊都要撥。"""
    with mock.patch.object(module, 'mono', clock), mock.patch('relay.door.mono', clock):
        yield


class Desk(unittest.IsolatedAsyncioTestCase):
    """MediaMTX 用一個普通的 socket 代替。"""
    KIND, port, status = None, None, None       # 要測的程式，和它用的埠。每個檔案不一樣，因為會同時跑；也不能用 32768 以上的，那是系統隨便分給別人的

    async def asyncSetUp(self):
        self.mtx = self.plug()
        self.door = self.KIND(Conf(srt_in='%s:%d' % self.mtx.getsockname()))
        self.task = asyncio.create_task(self.door.run(HERE, self.port, self.status))
        await self.until(lambda: self.door.to)
        logging.disable(logging.WARNING)

    async def asyncTearDown(self):
        logging.disable(logging.NOTSET)
        self.task.cancel()
        await asyncio.wait((self.task,))

    def plug(self, to=None, at=HERE):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(s.close)
        s.setblocking(False)
        s.bind((at, 0))
        if to:
            s.connect((HERE, to))
        return s

    async def until(self, done):
        for _ in range(200):
            if (got := done()):
                return got
            await asyncio.sleep(.01)
        self.fail('等不到')

    async def hear(self, s, secs=1.0):
        """收一個。沒有就是 None。"""
        return (await self.who(s, secs))[0]

    async def who(self, s, secs=1.0):
        """收一個：(內容, 從哪裡來)。"""
        try:
            return await asyncio.wait_for(asyncio.get_running_loop().sock_recvfrom(s, 2048), secs)
        except TimeoutError:
            return None, None

    async def ask(self, s, data):
        s.send(data)
        return await self.hear(s)


class Real(unittest.IsolatedAsyncioTestCase):
    """真的 MediaMTX 送（有加密）、真的 MediaMTX 收。中間經過 self.road，要測的程式在 DOOR 這個埠。"""
    KIND, NEAR, IN, DOOR, API, STATUS = (None,) * 6     # 埠也是每個檔案不一樣：送的那一端連到 NEAR；收的那一端在 IN
    road = sender = None
    COMMON = 'logDestinations: [stdout]\nrtsp: false\nhls: false\nwebrtc: false\nmoq: false\nrtmp: false\n'
    PASS = 'correct-horse-battery-staple'

    async def asyncSetUp(self):
        random.seed(3)
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        self.relay = self.start('relay', f'srt: true\nsrtAddress: {HERE}:{self.IN}\napi: true\napiAddress: {HERE}:{self.API}\nauthInternalUsers:\n'
                                f'  - {{user: any, pass: , permissions: [{{action: publish}}, {{action: api}}]}}\npaths:\n  live/x:\n    srtPublishPassphrase: {self.PASS}\n')
        logging.disable(logging.WARNING)
        self.server = asyncio.create_task(self.KIND(Conf(srt_in=f'{HERE}:{self.IN}')).run(HERE, self.DOOR, self.STATUS))
        self.http = aiohttp.ClientSession()
        await self.until('MediaMTX 沒有起來', self.conns)

    async def asyncTearDown(self):
        logging.disable(logging.NOTSET)
        self.road.close()
        await self.http.close()
        self.server.cancel()
        await asyncio.wait((self.server,))
        for p in self.sender, self.relay:
            p.kill()
            p.wait()

    def start(self, name, text):
        (self.dir / f'{name}.yml').write_text(self.COMMON + text)
        with open(self.dir / f'{name}.log', 'wb') as f:
            return subprocess.Popen(['mediamtx', self.dir / f'{name}.yml'], stdout=f, stderr=f)

    def stream(self, road, passphrase=PASS):
        self.road = road
        self.sender = self.start('sender', 'srt: false\npaths:\n  x:\n    alwaysAvailable: true\n    alwaysAvailableFile: /cards/offline-landscape.mp4\n    forward:\n'
                                 f'      - dest: "srt://{HERE}:{self.NEAR}?streamid=publish:live/x:u:p&passphrase={passphrase}&latency=2000"\n')

    async def conns(self):
        try:
            async with self.http.get(f'http://{HERE}:{self.API}/v3/srt/conns/list') as r:
                return {'all': (await r.json())['items']}
        except aiohttp.ClientError:
            return None

    async def live(self):
        return next((x for x in (await self.conns())['all'] if x['state'] == 'publish' and x['packetsReceived'] > 150), None)

    async def until(self, why, done, secs=25):
        for _ in range(secs * 10):
            if (got := await done()):
                return got
            await asyncio.sleep(.1)
        self.fail(why + '：\n' + self.said('relay')[-800:] + '\n' + self.said('sender')[-800:])

    def said(self, name):
        f = self.dir / f'{name}.log'
        return f.read_text() if f.exists() else ''

    async def told(self):
        async with self.http.get(f'http://{HERE}:{self.STATUS}/') as r:
            told = json.loads(await r.text())
        self.assertEqual(told['me'], HERE)                                                   # MediaMTX 看到的就是這個位址
        return told[self.KIND.TELLS]

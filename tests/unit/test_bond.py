"""聚合的接收端。先看排順序，再看註冊和各種亂送的，最後兩端都是真的 MediaMTX，中間用一支會分網路的手機。"""
import asyncio
import json
import logging
import os
import random
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import aiohttp

from phone import ACK, ALIVE, REG1, REG2, REG3, REG_ERR, REG_NGP, Phone
from relay import bond
from relay.bond import FAR, HELD, LAST, SLACK, WAIT, Bond, Link, Order
from relay.conf import Conf

HERE = '127.0.0.1'


class Ordered(unittest.TestCase):
    """時間是假的。每個封包 2 毫秒一個，快的網路要 40 毫秒，慢的要 140。"""

    def setUp(self):
        random.seed(5)
        self.links = [Link(i, None, 0) for i in range(2)]
        self.order, self.out = Order(), []

    def play(self, arrivals, until=None):
        """arrivals：[(什麼時候到, 哪個網路, 編號, 是不是重送)]。中間每 50 毫秒也會看一次有沒有等夠久的。"""
        arrivals, tick = sorted(arrivals), 0.0
        for t, i, n, again in [*arrivals, (until or arrivals[-1][0] + 2, None, None, None)]:
            while tick < t:
                self.out += [(tick, x) for x in self.order.skip(self.links, tick, [])]
                for x in self.links:
                    x.lag *= bond.CALM
                tick += .05
            if n is not None:
                self.out += [(t, x) for x in self.order.push(self.links[i], self.links, n, n, again, t)]
        return [n for _, n in self.out]

    @staticmethod
    def sent(numbers, slow=.3, gone=(), start=0.0):
        """手機照順序送，三成走慢的網路。gone：半路掉了的。"""
        for k, n in enumerate(numbers):
            i = int(random.random() < slow)
            if n not in gone:
                yield start + k * .002 + (.04, .14)[i], i, n, False

    def test_two_networks_come_out_in_order(self):
        self.assertEqual(self.play(self.sent(range(20000))), list(range(20000)))             # 40 秒：一開始先當作很慢，那個早就退掉了
        self.assertEqual(self.order.skipped, 0)
        self.assertLess(max(x.lag for x in self.links), .12)           # 慢的那個大約慢 100 毫秒，記得住

    def test_what_is_really_lost_is_let_go(self):
        """兩個網路都送到更後面了，就是掉了：馬上放行，MediaMTX 才會要求重送。重送的到了，直接往下送。"""
        got = self.play([*self.sent(range(5000), gone={3000, 3001}), (6.3, 0, 3000, True), (6.3, 1, 3001, True)])
        self.assertEqual([n for n in got if n not in (3000, 3001)], [n for n in range(5000) if n not in (3000, 3001)])
        self.assertEqual((self.order.skipped, got.count(3000), got.count(3001)), (2, 1, 1))
        seen = next(t for t, n in self.out if n == 3002)
        self.assertLess(seen - 3000 * .002, .14 + SLACK + .06)         # 慢的那個過了，再多等一下就好

    def test_neighbours_that_swap_places(self):
        """同一個網路裡，前後的封包偶爾也會對調。不能當作掉了。"""
        self.play([(t + (.008 if n % 50 == 9 else 0), i, n, a) for t, i, n, a in self.sent(range(3000))])
        self.assertEqual([n for _, n in self.out], list(range(3000)))

    def test_a_network_that_went_away_is_not_waited_for(self):
        """慢的那個不見了。一開始還會等它，過一陣子就只看剩下的那一個。"""
        self.play([*self.sent(range(2000)), *self.sent(range(2000, 20000), slow=0, gone={2500, 19000}, start=4.0)])
        waited = [next(t for t, n in self.out if n == k + 1) - (4.0 + (k + 1 - 2000) * .002 + .04) for k in (2500, 19000)]
        self.assertLess(waited[0], WAIT)
        self.assertLess(waited[1], .1)
        self.assertEqual(self.order.skipped, 2)

    def test_never_waits_longer_than_it_should(self):
        """慢的網路突然塞了 3 秒：不等它，快的那一個照樣往下送。"""
        late = [(t + (3 if i else 0), i, n, a) for t, i, n, a in self.sent(range(2000, 3000), start=4.0)]
        self.play([*self.sent(range(2000)), *late])
        fast = {n: t for t, i, n, _ in late if i == 0}
        self.assertLess(max(t - fast[n] for t, n in self.out if n in fast), WAIT + .06)
        self.assertEqual(sorted(n for _, n in self.out), list(range(3000)))                  # 晚到的也沒有丟掉

    def test_numbers_start_over(self):
        numbers = [(LAST - 500 + k) & LAST for k in range(2000)]
        self.assertEqual(self.play(self.sent(numbers, gone={LAST - 100, 700})), [n for n in numbers if n not in (LAST - 100, 700)])
        self.assertEqual(self.order.skipped, 2)

    def test_a_jump_does_not_hang(self):
        """編號突然跳很遠：不能一個一個數過去。"""
        t = time.process_time()
        for k in range(300):
            n = random.randrange(LAST)
            self.order.push(self.links[k % 2], self.links, n, n, False, k * .001)
            self.order.push(self.links[k % 2], self.links, n + FAR - 1 & LAST, n, False, k * .001)
        self.assertLess(time.process_time() - t, 3)

    def test_memory_stays_small(self):
        """不管慢的是哪一個、有沒有掉東西，都不能越積越多。"""
        for slow, gone in (0, ()), (1, ()), (0, set(range(500, 20000, 97))), (1, set(range(500, 20000, 97))):
            self.setUp()
            for t, i, n, again in sorted(self.sent(range(20000), gone=gone)):
                self.order.push(self.links[i ^ slow ^ 1], self.links, n, n, again, t)
                self.assertLessEqual(len(self.order.held), 200)
                self.assertLessEqual(max(len(x.past) for x in self.links), 200, (slow, len(gone)))
        for k in range(HELD * 2):                                                            # 一直缺，後面的一直來
            self.order.push(self.links[0], self.links, 30001 + k, k, False, 200 + k * 1e-6)
        self.assertLessEqual(len(self.order.held), HELD)


class Desk(unittest.IsolatedAsyncioTestCase):
    """註冊、轉送，還有不請自來的。MediaMTX 用一個普通的 socket 代替。"""

    async def asyncSetUp(self):
        self.mtx = self.plug()
        self.bond = Bond(Conf(srt_in='%s:%d' % self.mtx.getsockname()))
        self.port, self.status = self.free(), self.free()
        self.task = asyncio.create_task(self.bond.run(HERE, self.port, self.status))
        await self.until(lambda: self.bond.to)
        logging.getLogger('bond').setLevel(logging.ERROR)

    async def asyncTearDown(self):
        logging.getLogger('bond').setLevel(logging.NOTSET)
        self.task.cancel()
        await asyncio.wait((self.task,))
        self.assertEqual((self.bond.groups, self.bond.links), ({}, {}))

    def plug(self, to=None):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(s.close)
        s.setblocking(False)
        s.bind((HERE, 0))
        if to:
            s.connect((HERE, to))
        return s

    def free(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind((HERE, 0))
            return s.getsockname()[1]

    async def until(self, done):
        for _ in range(200):
            if (got := done()):
                return got
            await asyncio.sleep(.01)
        self.fail('等不到')

    async def hear(self, s, secs=1.0):
        """收一個。沒有就是 None。"""
        try:
            return await asyncio.wait_for(asyncio.get_running_loop().sock_recv(s, 2048), secs)
        except TimeoutError:
            return None

    async def ask(self, s, data):
        s.send(data)
        return await self.hear(s)

    async def joined(self, links=2):
        """註冊好的一支手機：(每個網路的 socket, id)。"""
        nets, half = [self.plug(self.port) for _ in range(links)], os.urandom(256)
        id = (await self.ask(nets[0], REG1 + half))[2:]
        for s in nets:
            self.assertEqual((await self.ask(s, REG2 + id))[:2], REG3)
        return nets, id

    @staticmethod
    def packet(n, peer=7, again=False, size=1332):
        return n.to_bytes(4) + bytes([0xe0 | 4 * again]) + bytes(7) + peer.to_bytes(4) + os.urandom(size - 16)

    async def test_register(self):
        one, two, half = self.plug(self.port), self.plug(self.port), os.urandom(256)
        self.assertEqual((await self.ask(one, REG2 + half))[:2], REG_NGP)                    # Moblin 和 BELABOX 都先這樣問，要回答才會送 REG1
        got = await self.ask(one, REG1 + half)
        self.assertEqual((got[:130], len(got)), (REG2 + half[:128], 258))
        self.assertNotEqual(got[130:], half[128:])
        self.assertFalse(self.bond.groups)                                                   # 到這裡為止，什麼都沒有留下
        self.assertEqual((await self.ask(two, got))[:2], REG3)                               # 先送到的不一定是剛才那個網路
        self.assertEqual((await self.ask(one, got))[:2], REG3)
        self.assertEqual((await self.ask(one, got))[:2], REG3)                               # 再註冊一次也可以
        self.assertEqual([len(g.links) for g in self.bond.groups.values()], [2])

    async def test_an_answer_that_is_too_old(self):
        one, half = self.plug(self.port), os.urandom(256)
        id = (await self.ask(one, REG1 + half))[2:]
        with mock.patch.object(bond, 'mono', lambda: time.monotonic() + 2 * bond.SEAL):
            self.assertEqual((await self.ask(one, REG2 + id))[:2], REG_NGP)
        self.assertEqual((await self.ask(one, REG2 + id[:-1] + bytes([id[-1] ^ 1])))[:2], REG_NGP)
        self.assertEqual((await self.ask(one, REG2 + id))[:2], REG3)

    async def test_keepalive_comes_back(self):
        (one, two), _ = await self.joined()
        said = ALIVE + os.urandom(8)
        self.assertEqual(await self.ask(one, said), said + bytes(22))                        # 補到 32 個：有的電信業者會丟掉太小的
        self.assertIsNone(await self.hear(two, .1))

    async def test_strangers_are_ignored(self):
        """沒註冊的人送什麼都不理。有回答的，也不會比他送的多，不能拿來攻擊別人。"""
        one = self.plug(self.port)
        for data in ALIVE, self.packet(1), b'\x80\0' + bytes(62), REG1, REG1 + bytes(255), REG2 + bytes(10), REG3, REG_NGP + bytes(256), b'', b'\x92':
            self.assertIsNone(await self.ask(one, data) if data in (ALIVE, REG1) else (one.send(data), await self.hear(one, .05))[1])
        self.assertIsNone(await self.hear(self.mtx, .1))
        for data in REG1 + os.urandom(256), REG2 + os.urandom(256):
            self.assertLessEqual(len(await self.ask(one, data)), len(data))

    async def test_every_ten_packets_are_confirmed(self):
        (one, two), _ = await self.joined()
        for n in range(1, 10):
            one.send(self.packet(n))
        self.assertIsNone(await self.hear(one, .1))
        two.send(self.packet(10))
        self.assertIsNone(await self.hear(two, .1))                                          # 每個網路分開數
        one.send(self.packet(11))
        got = await self.hear(one)
        self.assertEqual((got[:4], len(got)), (ACK + b'\0\0', 44))
        self.assertEqual([int.from_bytes(got[i:i + 4]) for i in range(4, 44, 4)], [*range(1, 10), 11])

    async def test_through_to_mediamtx_and_back(self):
        (one, two), _ = await self.joined()
        hello, numbers = b'\x80\0' + os.urandom(62), list(range(100, 150))
        one.send(hello)
        self.assertEqual(await self.hear(self.mtx), hello)
        for n in [n for n in numbers if n % 3] + [n for n in numbers if n % 3 == 0]:         # 慢的那個網路晚到
            (one if n % 3 else two).send(self.packet(n))
        got = [await self.hear(self.mtx) for _ in numbers]
        self.assertEqual([int.from_bytes(x[:4]) for x in got], numbers)                      # 順序是對的

        [group] = self.bond.groups.values()
        self.assertFalse(group.taken)
        while await self.hear(one, .05) or await self.hear(two, .05):
            pass
        back, both = group.line.getsockname(), b'\x80\x02' + bytes(42)
        self.mtx.sendto(both, back)
        self.assertEqual([await self.hear(one), await self.hear(two)], [both, both])         # SRT 的 ACK：每個網路都送，先到的就有用
        self.assertTrue(group.taken)
        only = b'\x80\x03' + bytes(18)
        two.send(self.packet(150))
        await self.hear(self.mtx)
        self.mtx.sendto(only, back)
        self.assertEqual([await self.hear(two), await self.hear(one, .1)], [only, None])     # 要求重送：只送最近有聲音的那個

    async def test_the_app_connects_again(self):
        """手機沒有重新註冊，只是裡面的 SRT 重新連線：編號從別的地方開始，還在路上的舊封包也不能擋住新的。"""
        (one, two), _ = await self.joined()
        for data in self.packet(900001), self.packet(900002), self.packet(5, peer=8), self.packet(900003), self.packet(6, peer=8):
            one.send(data)
            self.assertEqual(await self.hear(self.mtx, .2), data)

    async def test_mediamtx_moved(self):
        """MediaMTX 重開之後換了位址：下一次連線就送到新的地方。"""
        (one, _), _ = await self.joined()
        one.send(self.packet(1))
        await self.hear(self.mtx)
        new = self.plug()
        self.bond.to = new.getsockname()
        one.send(self.packet(2))
        self.assertTrue(await self.hear(self.mtx))
        one.send(b'\x80\0' + bytes(62))
        self.assertTrue(await self.hear(new))

    async def test_no_room_for_floods(self):
        """佔著位子卻一直沒有被 MediaMTX 收下的，先請他走。已經在直播的不受影響。"""
        nets, _ = await self.joined()
        [live] = self.bond.groups.values()
        nets[0].send(b'\x80\0' + bytes(62))
        await self.hear(self.mtx)
        self.mtx.sendto(b'\x80\x02' + bytes(42), live.line.getsockname())
        await self.until(lambda: live.taken)
        for _ in range(10):
            await self.joined(1)
        self.assertEqual((len(self.bond.groups), live in self.bond.groups.values()), (1 + bond.NEW, True))
        for i in range(40):                                                                  # 很多個位址
            half = os.urandom(128)
            self.bond._register(REG2, half + self.bond._seal(half, time.monotonic()), (f'192.0.2.{i}', 5), time.monotonic())
        self.assertEqual((len(self.bond.groups), live in self.bond.groups.values()), (bond.GROUPS, True))
        self.assertEqual(len(self.bond.links), 2 + bond.GROUPS - 1)

        more = [self.plug(self.port) for _ in range(bond.LINKS)]
        said = [(await self.ask(s, REG2 + live.id))[:2] for s in more]
        self.assertEqual((said.count(REG3), said[-1]), (bond.LINKS - 2, REG_ERR))
        for g in self.bond.groups.values():
            g.taken = 1
        self.assertFalse(self.bond._join(os.urandom(256), ('192.0.2.99', 5), time.monotonic()))                # 全部都在直播：真的滿了

    async def test_quiet_networks_expire(self):
        (one, two), id = await self.joined()
        one.send(b'\x80\0' + bytes(62))
        await self.hear(self.mtx)
        [group] = self.bond.groups.values()
        group.taken, at = 1, time.monotonic()
        with mock.patch.object(bond, 'mono', lambda: at + bond.FAINT):
            await self.ask(two, ALIVE)
            self.assertEqual([len(x) for x in self.bond.status().values()], [1])             # 5 秒沒有聲音：畫面上先不算它
        with mock.patch.object(bond, 'mono', lambda: at + bond.QUIET + 1):
            other = REG2 + os.urandom(128)
            other += self.bond._seal(other[2:], bond.mono())
            self.assertEqual((await self.ask(one, other))[:2], REG_ERR)                      # 換一組來註冊，不能替舊的續命
            self.bond.sweep()
            self.assertEqual((len(group.links), len(self.bond.links)), (1, 1))
            self.assertEqual((await self.ask(one, other))[:2], REG3)
        with mock.patch.object(bond, 'mono', lambda: at + 2 * bond.QUIET + 9):
            self.bond.sweep()
        self.assertEqual((self.bond.groups, self.bond.links, group.line), ({}, {}, None))

    async def test_noise(self):
        """已經註冊的手機亂送：不能當掉，也不能影響別人。"""
        random.seed(8)
        nets, _ = await self.joined()
        (good, _), _ = await self.joined()
        for k in range(4000):
            kind = random.choice((b'', ALIVE, ACK, REG1, REG2, REG3, b'\x80\0', b'\x80\x02', b'\x80\x05', b'\0\0', b'\x7f\xff'))
            nets[k % 2].send(kind + random.randbytes(random.choice((0, 1, 2, 13, 14, 15, 30, 256, 1330, 1500))))
            if k % 40 == 0:
                await asyncio.sleep(0)
        self.bond.flush()
        self.bond.sweep()
        while await self.hear(self.mtx, .05):
            pass
        good.send(self.packet(1, peer=9))
        self.assertEqual((await self.hear(self.mtx))[12:16], b'\0\0\0\x09')
        self.assertFalse(self.task.done())


class Real(unittest.IsolatedAsyncioTestCase):
    """真的 MediaMTX 送（有加密）、真的 MediaMTX 收。中間的手機有兩個網路，一快一慢。"""
    COMMON = 'logDestinations: [stdout]\nrtsp: false\nhls: false\nwebrtc: false\nmoq: false\nrtmp: false\n'
    PASS = 'correct-horse-battery-staple'

    async def asyncSetUp(self):
        random.seed(3)
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        self.relay = self.start('relay', f'srt: true\nsrtAddress: {HERE}:11890\napi: true\napiAddress: {HERE}:11997\nauthInternalUsers:\n'
                                f'  - {{user: any, pass: , permissions: [{{action: publish}}, {{action: api}}]}}\npaths:\n  live/x:\n    srtPublishPassphrase: {self.PASS}\n')
        logging.getLogger('bond').setLevel(logging.ERROR)
        self.server = asyncio.create_task(Bond(Conf(srt_in=f'{HERE}:11890')).run(HERE, 11892, 11800))
        self.http = aiohttp.ClientSession()
        await self.until('MediaMTX 沒有起來', self.conns)

    async def asyncTearDown(self):
        logging.getLogger('bond').setLevel(logging.NOTSET)
        for x in self.phone, self.http:
            r = x.close()
            if r:
                await r
        self.server.cancel()
        await asyncio.wait((self.server,))
        for p in self.sender, self.relay:
            p.kill()
            p.wait()

    def start(self, name, text):
        (self.dir / f'{name}.yml').write_text(self.COMMON + text)
        with open(self.dir / f'{name}.log', 'wb') as f:
            return subprocess.Popen(['mediamtx', self.dir / f'{name}.yml'], stdout=f, stderr=f)

    def stream(self, *nets, passphrase=PASS):
        self.phone = Phone(11600, (HERE, 11892), *nets)
        self.sender = self.start('sender', 'srt: false\npaths:\n  x:\n    alwaysAvailable: true\n    alwaysAvailableFile: /cards/offline-landscape.mp4\n    forward:\n'
                                 f'      - dest: "srt://{HERE}:11600?streamid=publish:live/x:u:p&passphrase={passphrase}&latency=2000"\n')

    async def conns(self):
        try:
            async with self.http.get(f'http://{HERE}:11997/v3/srt/conns/list') as r:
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
        self.fail(why + '：\n' + '\n'.join((self.dir / f'{n}.log').read_text()[-800:] for n in ('relay', 'sender') if (self.dir / f'{n}.log').exists()))

    async def nets(self):
        async with self.http.get(f'http://{HERE}:11800/') as r:
            told = json.loads(await r.text())
        self.assertEqual(told['me'], HERE)                                                   # MediaMTX 看到的就是這個位址
        return told['nets']

    async def test_two_networks_one_stream(self):
        self.stream({'ms': 20, 'jitter': 20}, {'ms': 110, 'jitter': 40})
        first = await self.until('沒有接上', self.live)
        await asyncio.sleep(8)
        one = await self.live()
        self.assertEqual(one['id'], first['id'])
        got, lost, again = (one[k] - first[k] for k in ('packetsReceived', 'packetsReceivedLoss', 'packetsReceivedRetrans'))
        self.assertGreater(got, 300)
        self.assertLessEqual(lost + again, got * .02, (got, lost, again))                    # 慢的網路晚到，不會被當成掉了
        a, b = (n.sent for n in self.phone.nets)
        self.assertGreater(min(a, b), .1 * (a + b), (a, b))                                  # 兩個網路都有用到
        self.assertEqual(one['packetsReceivedUndecrypt'], 0)
        nets = await self.nets()
        self.assertEqual([len(x) for x in nets.values()], [2])
        self.assertIn(one['remoteAddr'], nets)                                               # app 靠這個知道是哪一支手機
        self.assertNotIn(self.PASS, json.dumps(nets))

        # 快的那個斷了：同一條連線繼續，缺的補得回來。再換一個位址接回來
        self.phone.nets[0].down = True
        await asyncio.sleep(6)
        two = await self.live()
        self.assertEqual(two and two['id'], one['id'])
        self.assertGreater(two['packetsReceivedUnique'] - one['packetsReceivedUnique'], 200)
        self.phone.nets[0].move()
        self.phone.nets[0].down = False
        before = self.phone.nets[0].sent
        await asyncio.sleep(5)
        three = await self.live()
        self.assertEqual(three and three['id'], one['id'])
        self.assertGreater(self.phone.nets[0].sent - before, 50)
        missing = three['packetsReceivedLoss'] - (three['packetsReceivedRetrans'] - three['packetsReceivedDrop'])
        self.assertLessEqual(missing, .01 * three['packetsReceived'], three)
        self.assertEqual(self.phone.wrong, [])

    async def test_wrong_passphrase(self):
        """密碼不對的，MediaMTX 會自己拒絕，跟只用一個網路時一樣。"""
        await self.turned_away('wrong-wrong-wrong', 'invalid passphrase')

    async def test_no_passphrase(self):
        """有些 App 同時用兩個網路時，不會送出密碼。原因要看得出來，也看得出是從聚合來的（engine.py 的 refused）。"""
        await self.turned_away('', 'passphrase not provided')

    async def turned_away(self, passphrase, why):
        self.stream({'ms': 5}, {'ms': 5}, passphrase=passphrase)

        async def refused():
            return any(f'[conn {HERE}:' in x and f'closed: {why}' in x for x in (self.dir / 'relay.log').read_text().splitlines())
        await self.until('沒有拒絕', refused)
        self.assertIsNone(await self.live())
        self.assertEqual(await self.nets(), {})

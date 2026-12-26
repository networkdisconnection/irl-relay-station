"""連到一半換了連接埠的連線。先看認得出誰、不理誰，最後兩端都是真的 MediaMTX，中間放一台會換連接埠的路由器。"""
import asyncio
import os
import random
import socket
import time
import unittest
from unittest import mock

from lines import HERE, Desk, Real, later
from relay import roam
from relay.roam import FIRST, GREETS, LAST, LINES, NEW, QUIET, WAITING, Roam

ACK, BYE = b'\x80\x02', b'\x80\x05'


def hello(me, step=FIRST, to=bytes(4), more=b''):
    """打招呼的封包。me：寄件人自己的編號。"""
    return (b'\x80\0' + bytes(10) + to + os.urandom(20) + step + me + os.urandom(20) + more).ljust(64, b'\0')


def packet(to, kind=None, size=1332):
    """收件人是 to 的封包。沒有 kind 的是影像。"""
    return (kind or b'\0\0') + os.urandom(10) + to + os.urandom(size - 16)


class Lines(Desk):
    KIND, port, status = Roam, 13891, 13800

    async def asyncSetUp(self):
        self.gate = self.plug()                 # 隔離規則的替身
        for name, value in ('gateway', lambda: HERE), ('HERE', self.gate.getsockname()[1]):
            p = mock.patch.object(roam, name, value)
            p.start()
            self.addCleanup(p.stop)
        await super().asyncSetUp()

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.assertEqual((self.door.lines, self.door.known), ({}, {}))

    async def meet(self, at=HERE):
        """打完招呼、已經收下的一條：(對方的 socket, MediaMTX 那邊看到的位址, MediaMTX 給的編號)。"""
        s, me, id = self.plug(self.port, at), os.urandom(4), os.urandom(4)
        s.send(first := hello(me))
        self.assertEqual(await self.hear(self.mtx), first)
        [line] = [x for x in self.door.lines.values() if x.key[1] == me]
        back = line.sock.getsockname()
        for step, mine in (FIRST, me), (LAST, id):
            self.mtx.sendto(answer := hello(mine, step, me), back)
            self.assertEqual(await self.hear(s), answer)
        s.me, s.answer = me, answer
        return s, back, id

    def plug(self, *args, **more):
        s = super().plug(*args, **more)
        return Named(s) if args else s

    async def test_nothing_is_changed(self):
        s, back, id = await self.meet()
        for size in 16, 44, 1332, 1472:
            s.send(there := packet(id, size=size))
            self.assertEqual(await self.hear(self.mtx), there)
            self.mtx.sendto(here := packet(s.me, size=size), back)
            self.assertEqual(await self.hear(s), here)
        self.assertEqual(self.door.status(), {'%s:%d' % back: 0})

    async def test_the_port_changes(self):
        """從新的連接埠送來：同一條連線，回覆也送到新的。舊的那邊還在路上的照收，不算又換了一次。"""
        old, back, id = await self.meet()
        for n in range(1, 4):
            new = self.plug(self.port)
            for s in new, old, new:
                s.send(data := packet(id))
                got, who = await self.who(self.mtx)
                self.assertEqual((got, who), (data, back))
            self.mtx.sendto(data := packet(old.me, ACK, 44), back)
            self.assertEqual([await self.hear(new), await self.hear(old, .1)], [data, None])
            self.assertEqual(self.door.status(), {'%s:%d' % back: n})
            old, new.me = new, old.me

    async def test_another_address_is_not_the_same_person(self):
        """編號對了，但是從別的 IP 來：不理。不然知道編號的人，就可以把別人的畫面叫到自己那裡，或是叫它斷線。"""
        s, back, id = await self.meet()
        thief = self.plug(self.port, '127.0.0.9')
        for data in packet(id), packet(id, ACK, 44), packet(id, BYE, 16):
            thief.send(data)
        s.send(data := packet(id))
        self.assertEqual(await self.hear(self.mtx), data)                                    # 前面那三個都沒有傳過去
        self.mtx.sendto(data := packet(s.me), back)
        self.assertEqual([await self.hear(s), await self.hear(thief, .1)], [data, None])
        self.assertEqual(self.door.status(), {'%s:%d' % back: 0})
        thief.send(data := hello(s.me, LAST))                                                # 拿同一個編號來打招呼：當成另一位，拿不到別人的回答
        got, who = await self.who(self.mtx)
        self.assertEqual((got, who == back, await self.hear(thief, .1)), (data, False, None))

    async def test_the_port_changes_while_they_say_hello(self):
        """MediaMTX 說收下了，可是連接埠剛好換掉，回答送到舊的那邊。它只說一次，所以對方再問的時候，由這裡再說一次。"""
        old, me, id = self.plug(self.port), os.urandom(4), os.urandom(4)
        old.send(hello(me))
        await self.hear(self.mtx)
        [line] = self.door.lines.values()
        back = line.sock.getsockname()
        new = self.plug(self.port)
        new.send(second := hello(me, LAST))
        got, who = await self.who(self.mtx)
        self.assertEqual((got, who), (second, back))                                         # 打招呼打到一半換的：還是同一條，MediaMTX 才認得它自己發的 cookie
        self.mtx.sendto(answer := hello(id, LAST, me), back)
        self.assertEqual(await self.hear(new), answer)
        third = self.plug(self.port)
        self.assertEqual(await self.ask(third, second), answer)
        self.assertIsNone(await self.hear(self.mtx, .1))                                     # 不用再去煩 MediaMTX
        third.send(data := packet(id))
        self.assertEqual(await self.hear(self.mtx), data)

    async def test_the_same_number_again(self):
        """有的 App 每次都用同一個編號。斷線之後從頭打招呼，就是一條新的連線，不能拿上一次的回答去應付。"""
        s, back, id = await self.meet()
        again = self.plug(self.port)
        again.send(hello(s.me))                                                              # 剛收下就又來一個第一步：是還在路上的，不理
        self.assertEqual([await self.hear(self.mtx, .1), await self.hear(again, .1)], [None, None])
        with later(roam, lambda: time.monotonic() + WAITING + 1):
            again.send(first := hello(s.me))
            got, who = await self.who(self.mtx)
            self.assertEqual(got, first)
            self.assertNotEqual(who, back)
            self.assertEqual((len(self.door.lines), self.door.known), (1, {}))

    async def test_strangers_are_ignored(self):
        """不認得的編號、太短的、不是打招呼的：都不理，也不回答。"""
        await self.meet()
        s = self.plug(self.port)
        for data in b'', b'\x80', packet(os.urandom(4)), packet(bytes(4)), packet(bytes(4), BYE, 16), hello(os.urandom(4))[:63], bytes(16):
            s.send(data)
        self.assertEqual([await self.hear(s, .1), await self.hear(self.mtx, .1)], [None, None])
        self.assertEqual(len(self.door.lines), 1)

    async def test_the_end(self):
        """說了再見就收掉：不管是哪一邊說的，都要先傳過去。"""
        s, back, id = await self.meet()
        s.send(bye := packet(id, BYE, 16))
        self.assertEqual(await self.hear(self.mtx), bye)
        self.assertEqual((self.door.lines, self.door.known), ({}, {}))
        s, back, id = await self.meet()
        self.mtx.sendto(bye := packet(s.me, BYE, 16), back)
        self.assertEqual(await self.hear(s), bye)
        self.assertEqual((self.door.lines, self.door.known), ({}, {}))

    async def test_turned_away(self):
        """MediaMTX 不收的（例如 passphrase 不對），把原因傳回去就收掉。"""
        s, me = self.plug(self.port), os.urandom(4)
        s.send(hello(me))
        await self.hear(self.mtx)
        [line] = self.door.lines.values()
        self.mtx.sendto(no := hello(os.urandom(4), (1002).to_bytes(4), me), line.sock.getsockname())
        self.assertEqual(await self.hear(s), no)
        self.assertEqual(self.door.lines, {})

    async def test_no_room_for_floods(self):
        """滿了的話，請走的是還沒被收下、又安靜了一秒的。還在打招呼的、已經在用的，都不受影響。"""
        live, back, id = await self.meet()
        s, first, at = self.plug(self.port), hello(os.urandom(4)), time.monotonic()
        self.door.got(hello(os.urandom(4)), ('192.0.2.251', 5), at)                          # 別人的，也還沒被收下
        for data in first, *(hello(os.urandom(4)) for _ in range(3 * NEW)):
            self.door.got(data, s.getsockname(), at)
        before = list(self.door.lines)
        self.assertEqual((len(before), before[2][1]), (2 + NEW, first[40:44]))               # 多的都不收，也不會把前面的擠掉
        self.door.got(first, s.getsockname(), at + 1.1)
        self.door.got(more := hello(os.urandom(4)), s.getsockname(), at + 1.1)
        self.assertEqual(list(self.door.lines), [*before[:3], *before[4:], (HERE, more[40:44])])       # 請走的是自己的，不是別人的
        for i in range(2 * LINES):                                                           # 很多個 IP
            self.door.got(hello(os.urandom(4)), (f'192.0.2.{i}', 5), at + 1.1)
        self.assertEqual((len(self.door.lines), sum(x[0] == HERE for x in self.door.lines)), (LINES, 1 + 2))       # 安靜的那幾條讓出來了
        while await self.hear(self.mtx, .05):
            pass
        live.send(data := packet(id))
        self.assertEqual(await self.hear(self.mtx), data)
        for x in self.door.lines.values():
            x.answer, x.taken = x.answer or hello(os.urandom(4), LAST), at
        self.door.got(hello(os.urandom(4)), ('192.0.2.250', 5), at + 9)
        self.assertEqual((len(self.door.lines), id in self.door.known), (LINES, True))

    async def test_greeting_all_the_time(self):
        """同一條一直打招呼：每秒最多轉過去幾次，正常的不會到。"""
        s, first, at = self.plug(self.port), hello(os.urandom(4)), time.monotonic()
        for seconds in 0, .9, 1:
            for _ in range(3 * GREETS):
                self.door.got(first, s.getsockname(), at + seconds)
        n = 0
        while await self.hear(self.mtx, .05):
            n += 1
        self.assertEqual(n, 2 * GREETS)

    async def test_silence(self):
        s, back, id = await self.meet()
        self.plug(self.port).send(hello(os.urandom(4)))
        await self.until(lambda: len(self.door.lines) == 2)
        at = time.monotonic()
        with later(roam, lambda: at + WAITING + 1):
            self.door.sweep()
            self.assertEqual(list(self.door.known), [id])
            self.assertEqual(len(self.door.lines), 1)
        with later(roam, lambda: at + QUIET + 1):
            self.door.sweep()
        self.assertEqual((self.door.lines, self.door.known), ({}, {}))

    async def test_mediamtx_moved(self):
        """MediaMTX 重開之後換了位址：下一次連線就送到新的地方。"""
        await self.meet()
        old, self.mtx = self.mtx, self.plug()
        self.door.to = self.mtx.getsockname()
        s, _, id = await self.meet()
        s.send(data := packet(id))
        self.assertEqual([await self.hear(self.mtx), await self.hear(old, .1)], [data, None])

    async def test_still_here(self):
        """每隔幾秒跟隔離規則說還在。它靠這個知道要轉到哪裡，所以要從收封包的那個埠送出去。還不知道 MediaMTX 在哪裡的時候不能說。"""
        self.door.here()
        said, who = await self.who(self.gate)
        self.assertEqual((said, who), (bytes(16), (HERE, self.port)))
        self.assertIn((3, self.door.here), self.door.works())
        while await self.hear(self.gate, .1):
            pass
        self.door.to = None
        self.door.here()
        self.assertIsNone(await self.hear(self.gate, .1))

    async def test_noise(self):
        """亂送的：不能當掉，也不能影響別人。"""
        random.seed(8)
        good, back, id = await self.meet()
        bad, _, other = await self.meet()
        loose = self.plug(self.port)
        for k in range(4000):
            kind = random.choice((b'', b'\x80\0', ACK, BYE[:1], b'\0\0', b'\x7f\xff', b'\x90\0', b'\xff\xff'))
            head = (kind + random.randbytes(12))[:12] + random.choice((bytes(4), other, random.randbytes(4), b''))
            (bad, loose)[k % 2].send(head + random.randbytes(random.choice((0, 1, 20, 47, 48, 49, 1316, 1456))))
            if k % 40 == 0:
                await asyncio.sleep(0)
        while await self.hear(self.mtx, .05):
            pass
        self.door.sweep()
        good.send(data := packet(id))
        self.assertEqual(await self.hear(self.mtx), data)
        self.assertFalse(self.task.done())


class Named:
    """多記兩件事的 socket：自己的編號，和 MediaMTX 說收下了的那個回答。"""

    def __init__(self, s):
        self.s, self.me, self.answer = s, None, None

    def __getattr__(self, name):
        return getattr(self.s, name)


class Router:
    """路由器的替身。move()：對外的連接埠換掉，舊的從此不通。stop()：線路整個斷了。"""

    def __init__(self, port, to):
        self.to, self.back, self.out = to, None, None
        self.near = self._open(self._leave)
        self.near.bind((HERE, port))
        self.move()

    def _open(self, work):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setblocking(False)
        asyncio.get_running_loop().add_reader(s, work)
        return s

    def move(self):
        self.stop()
        self.out = self._open(self._enter)
        self.out.connect(self.to)

    def stop(self):
        if self.out:
            asyncio.get_running_loop().remove_reader(self.out)
            self.out.close()
            self.out = None

    def close(self):
        self.stop()
        asyncio.get_running_loop().remove_reader(self.near)
        self.near.close()

    def _leave(self):
        try:
            while True:
                data, self.back = self.near.recvfrom(2048)
                if self.out:
                    self.out.send(data)
        except OSError:
            pass

    def _enter(self):
        try:
            while True:
                self.near.sendto(self.out.recv(2048), self.back)
        except OSError:
            pass


class Moving(Real):
    """中間的路由器會把對外的連接埠換掉。"""
    KIND, NEAR, IN, DOOR, API, STATUS = Roam, 14600, 14890, 14891, 14997, 14800

    async def asyncSetUp(self):
        p = mock.patch.object(roam, 'gateway', lambda: HERE)
        p.start()
        self.addCleanup(p.stop)
        await super().asyncSetUp()

    async def test_the_stream_goes_on(self):
        self.stream(Router(self.NEAR, (HERE, self.DOOR)))
        first = await self.until('沒有接上', self.live)
        for _ in range(12):
            await asyncio.sleep(1)
            self.road.move()
        await asyncio.sleep(3)
        last = await self.live()
        self.assertEqual(last and last['id'], first['id'])                                   # 換了 12 次，還是同一條連線
        self.assertGreater(last['packetsReceivedUnique'] - first['packetsReceivedUnique'], 500)
        missing = last['packetsReceivedLoss'] - (last['packetsReceivedRetrans'] - last['packetsReceivedDrop'])
        self.assertEqual((missing, last['packetsReceivedUndecrypt']), (0, 0), last)          # 換過去的那一刻掉的，都補回來了
        self.assertEqual(await self.told(), {last['remoteAddr']: 12})                        # app 靠這個位址，知道是哪一條

    async def test_without_it_the_stream_breaks(self):
        """對照：同樣的路由器，直接連 MediaMTX。換了連接埠，它就不認得了，10 秒後斷線。"""
        self.stream(Router(self.NEAR, (HERE, self.IN)))
        first = await self.until('沒有接上', self.live)
        self.road.move()

        async def gone():
            return first['id'] not in [x['id'] for x in (await self.conns())['all']]
        await self.until('沒有斷線，這一組就不用測了', gone, 15)

    async def test_it_connects_again(self):
        """線路真的斷了一陣子：照樣重新連線，舊的那條不會卡住位子。"""
        self.stream(Router(self.NEAR, (HERE, self.DOOR)))
        first = await self.until('沒有接上', self.live)
        self.road.stop()
        await asyncio.sleep(12)
        self.road.move()

        async def back():
            x = await self.live()
            return x if x and x['id'] != first['id'] else None
        await self.until('沒有重新接上', back)
        self.assertEqual([*(await self.told()).values()], [0])

    async def test_wrong_passphrase(self):
        self.stream(Router(self.NEAR, (HERE, self.DOOR)), passphrase='wrong-wrong-wrong')

        async def refused():
            return 'closed: invalid passphrase' in self.said('relay')
        await self.until('沒有拒絕', refused)
        self.assertIsNone(await self.live())
        self.assertEqual(await self.told(), {})


if __name__ == '__main__':
    unittest.main()

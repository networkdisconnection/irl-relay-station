"""聚合（SRTLA）：手機同時用兩個網路送，在這裡合成一份，再交給 MediaMTX。

手機的 App 把同一條 SRT 連線拆開，每個封包挑一個網路送。這裡收齊、排回原本的順序再往下傳，所以對 MediaMTX 來說，
跟只用一個網路的手機沒有兩樣：連線碼、passphrase、加密都不用改，這裡也看不到畫面的內容。

一定要排順序：兩個網路一快一慢，封包的順序一定會亂。MediaMTX 一看到缺號就要求重送，而且沒有設定可以叫它等一下。
手機的 App 又會把「被要求重送」當成那個網路不好，慢的那一個就越用越少，最後等於沒有聚合。

協定是 BELABOX 訂的（github.com/BELABOX/srtla），Moblin、IRL Pro、IRLwhatever 都用這一種：
  手機送 REG1，裡面是自己亂取的 256 個位元組 → 這裡回 REG2，後半段換成這裡決定的 → 手機在每個網路上都送一次 REG2 → 各回一個 REG3
  之後從同一個網路每收到 10 個封包就回一個 ACK，手機靠它決定下一個封包走哪裡。

自己一個容器：對外多開一個 UDP 埠，每個封包都要處理，所以不跟帳號和金鑰放在一起。app 忙不過來的時候，直播也不能斷。
"""
import asyncio
import collections
import contextlib
import hashlib
import hmac
import json
import logging
import os
import signal
import socket
import time

from . import guard
from .conf import Conf
from .loop import every

log = logging.getLogger('bond')
mono = time.monotonic
PORT, STATUS = 8892, 8000                       # 手機連進來的；給 app 問現在誰用了幾個網路的
GROUPS, LINKS, NEW = 16, 16, 3                  # 最多幾支手機；一支手機幾個網路；同一個位址幾支還沒被 MediaMTX 收下的
QUIET, FAINT = 15, 5                            # 秒。這麼久沒有聲音，就當作那個網路沒有了；這麼久沒有聲音，畫面上就不算它
SEAL = 30                                       # 秒。REG2 要在這段時間裡送回來
BATCH = 64                                      # 一次最多處理幾個封包，再輪到別的事

KEEPALIVE, ACK, REG1, REG2, REG3, REG_ERR, REG_NGP = (n.to_bytes(2) for n in (0x9000, 0x9100, 0x9200, 0x9201, 0x9202, 0x9210, 0x9211))
SRT_HELLO, SRT_ACK, SRT_BYE = b'\x80\x00', b'\x80\x02', b'\x80\x05'
ID = 256

LAST, HALF = (1 << 31) - 1, 1 << 30             # SRT 的編號有 31 個位元，用完從 0 再開始
WAIT = .5                                       # 秒。缺的封包最多等這麼久。手機的緩衝是 3 秒，要留時間給重送
SLACK = .02                                     # 秒。同一個網路裡，前後的封包偶爾也會對調，所以看到後面的之後再等一下
CALM = .5 ** (1 / 100)                          # 每 0.05 秒乘一次，5 秒減一半：一個網路平常會慢多少，只記最近的
HELD, FAR = 2000, 5000                          # 最多先收著幾個封包；編號一次跳超過這麼多，就當作重新開始


def ahead(a, b):
    """編號 a 在 b 後面幾號。"""
    return ((a - b + HALF) & LAST) - HALF


class Link:
    """手機的一個網路。"""
    __slots__ = 'addr', 'group', 'heard', 'seen', 'past', 'lag', 'size', 'kbps'

    def __init__(self, addr, group, now):
        self.addr, self.group, self.heard = addr, group, now
        self.seen = []                          # 收到了、還沒回 ACK 的編號
        self.past = collections.deque()         # 這個網路送來的，比「接下來該送的」更後面的：(編號, 什麼時候到的)。重送的不算
        self.lag = WAIT                         # 比最快的那個網路慢多少。剛接上時不知道，先當作很慢
        self.size, self.kbps = 0, 0.0

    def passed(self, n):
        """什麼時候送來比 n 更後面的。還沒有就是 None。"""
        while self.past and ahead(self.past[0][0], n) <= 0:
            self.past.popleft()
        return self.past[0][1] if self.past else None


class Order:
    """把每個網路送來的封包排回原本的順序。只看編號和時間，所以可以單獨測。

    同一個網路送的幾乎不會亂，亂的是不同的網路之間。所以缺號的時候，先看每個網路是不是都送到更後面了：都過了就是真的掉了，
    放行後面的，MediaMTX 看到缺號就會要求重送；還沒過的，就等它平常會慢的那麼久。
    """

    def __init__(self, skipped=0):
        self.next = self.front = None           # 接下來該送的；看過最後面的
        self.held = {}                          # 先到的：{編號: (什麼時候到的, 內容)}
        self.gone = collections.deque(maxlen=50)                # 最近不等了的：(從哪個編號, 幾個, 什麼時候發現少了的)
        self.skipped = skipped                  # 一共有幾個沒有等到

    def push(self, link, links, n, data, again, now):
        """收進一個封包，回傳現在可以往下送的。again：這是重送的。"""
        out = []
        if self.next is None or ahead(n, self.next) > FAR:
            out += (self.held[k][1] for k in sorted(self.held, key=lambda k: ahead(k, self.next)))
            self.held.clear()
            self.next = self.front = n
        d, late = ahead(n, self.next), 0
        if not again:
            link.passed(self.next)              # 用不到的先清掉，不然會一直累積
            if d > 0 and (not link.past or ahead(n, link.past[-1][0]) > 0):
                link.past.append((n, now))
            if ahead(n, self.front) > 0:
                self.front = n
            elif d < 0:
                late = now - next((at for first, many, at in self.gone if 0 <= ahead(n, first) < many), now)
            else:
                late = now - self._after(n, now)
            if late > link.lag:
                link.lag = min(late, WAIT)
        if d < 0:                               # 來晚了，或是重送的：MediaMTX 自己會放回原位
            return [data]
        if d:
            self.held.setdefault(n, (now, data))
        else:
            out.append(data)
            self.next = n + 1 & LAST
            self._run(out)
        return self.skip(links, now, out)

    def _after(self, n, now):
        """編號比 n 大的，最早什麼時候到的。只看後面緊接著的那一個，差不多就是 n 走快的網路會到的時間。"""
        for i in range(1, 100):
            if (one := self.held.get(n + i & LAST)):
                return one[0]
        return now

    def _run(self, out):
        """後面已經到了的，接著送。"""
        while (one := self.held.pop(self.next, None)):
            out.append(one[1])
            self.next = self.next + 1 & LAST

    def skip(self, links, now, out):
        """缺的還要不要等。不等了就跳過去，把後面的放行。"""
        while self.held:
            n = self.next
            while n not in self.held:
                n = n + 1 & LAST
            at, many = self.held[n][0], ahead(n, self.next)
            if len(self.held) < HELD and now - at < WAIT and any(self._maybe(x, at, now) for x in links):
                break
            self.gone.append((self.next, many, at))
            self.skipped += many
            self.next = n
            self._run(out)
        return out

    def _maybe(self, link, at, now):
        """缺的那一個，還有可能從這個網路來嗎。at：什麼時候發現少了它。"""
        passed = link.passed(self.next)
        return now - at < link.lag * 1.25 + SLACK if passed is None else now - passed < SLACK


class Group:
    """一支手機：它的幾個網路，和往 MediaMTX 的那一條。"""

    def __init__(self, id, host):
        self.id, self.host = id, host
        self.links, self.last, self.most = {}, None, 0          # {位址: Link}；最近送東西來的是哪一個；最多同時有幾個
        self.line = self.to = None              # 往 MediaMTX 的 socket；它連到哪裡
        self.order, self.peer, self.before = Order(), None, None        # 這條 SRT 連線在 MediaMTX 那邊的編號；上一條的
        self.taken, self.count = None, 0        # MediaMTX 什麼時候收下的；一共幾個封包


class Bond:
    def __init__(self, conf):
        self.goal, self.to = conf.srt_in, None
        self.links, self.groups, self.sock = {}, {}, None
        self.secret = os.urandom(32)

    # ── 手機那一邊 ──

    def _outside(self):
        now = mono()
        for _ in range(BATCH):
            try:
                data, addr = self.sock.recvfrom(2048)
            except OSError:                     # 收完了
                return
            if data[:1] == REG1[:1]:
                self._register(data[:2], data[2:], addr, now)
            elif (link := self.links.get(addr)):
                self._from_phone(link, data, now)

    def _register(self, kind, id, addr, now):
        """REG1 不留下任何東西，所以偽造來源位址的人灌不滿這裡。拿得到 REG2 再送回來的，才是真的在那個位址。"""
        half = id[:ID // 2]
        if len(id) != ID or kind not in (REG1, REG2):
            return
        if kind == REG1:
            answer = REG2 + half + self._seal(half, now)
        elif id in self.groups or any(hmac.compare_digest(id, half + self._seal(half, now - ago)) for ago in (0, SEAL)):
            answer = REG3 if self._join(id, addr, now) else REG_ERR
        else:
            answer = REG_NGP                    # 不認得：手機會從 REG1 重新開始
        self._answer(answer, addr)

    def _seal(self, half, now):
        return hashlib.shake_256(self.secret + int(now // SEAL).to_bytes(8, signed=True) + half).digest(ID // 2)

    def _join(self, id, addr, now):
        """手機的一個網路加進來，或是再註冊一次。收不下，或是這個位址還在別的組裡，就是 False。"""
        link = self.links.get(addr)
        if not link:
            group = self.groups.get(id) or self._admit(id, addr[0])
            if not group or len(group.links) >= LINKS:
                return False
            link = self.links[addr] = group.links[addr] = Link(addr, group, now)
            group.most = max(group.most, len(group.links))
        if link.group.id != id:                 # 不能算它有聲音，不然舊的那一組永遠不會過期
            return False
        link.heard = now
        return True

    def _admit(self, id, host):
        """多收一支手機。滿了的話，先請還沒被 MediaMTX 收下的離開：連線碼不對的，永遠不會被收下。"""
        new = [g for g in self.groups.values() if not g.taken]
        mine = [g for g in new if g.host == host]
        if len(mine) >= NEW:
            self._drop(mine[0])
        elif len(self.groups) >= GROUPS:
            if not new:
                return None
            self._drop(new[0])
        group = self.groups[id] = Group(id, host)
        return group

    def _from_phone(self, link, data, now):
        link.heard, group = now, link.group
        if data[:2] == KEEPALIVE:               # 原樣送回去，手機用它量這個網路的來回時間
            self._answer(data, link.addr)
        elif len(data) >= 16 and data[0] & 0x80:                # 控制用的，不用排隊
            group.last = link
            self._deliver(group, data)
        elif len(data) >= 16:
            group.last = link
            group.count += 1
            link.size += len(data)
            link.seen.append(data[:4])
            if len(link.seen) == 10:
                self._send(ACK + b'\0\0' + b''.join(link.seen), link.addr)
                link.seen.clear()
            for one in self._sorted(group, link, data, now):
                self._deliver(group, one)

    def _sorted(self, group, link, data, now):
        peer = data[12:16]
        if peer == group.before:                # 重新連線之後，還有上一條的在路上
            return [data]
        if peer != group.peer:
            group.before, group.peer, group.order = group.peer, peer, Order(group.order.skipped)
            for x in group.links.values():
                x.past.clear()
        return group.order.push(link, group.links.values(), int.from_bytes(data[:4]), data, bool(data[4] & 4), now)

    def _answer(self, data, addr):
        """這個協定自己的訊息，有的只有 2 個位元組。有的電信業者會丟掉太小的封包，所以補到 32 個，手機只看前面。"""
        self._send(data.ljust(32, b'\0'), addr)

    def _send(self, data, addr):
        with contextlib.suppress(OSError):      # 送不出去就算了：該重送的，手機和 MediaMTX 會自己重送
            self.sock.sendto(data, addr)

    # ── MediaMTX 那一邊 ──

    def _deliver(self, group, data):
        if not group.line or data[:2] == SRT_HELLO and group.to != self.to:         # MediaMTX 重開之後，位址可能會變
            if not self.to:
                return
            self._shut(group)
            group.line, group.to = socket.socket(socket.AF_INET, socket.SOCK_DGRAM), self.to
            group.line.setblocking(False)
            group.line.connect(self.to)
            asyncio.get_running_loop().add_reader(group.line, self._inside, group)
        with contextlib.suppress(OSError):
            group.line.send(data)

    def _inside(self, group):
        for _ in range(BATCH):
            try:
                data = group.line.recv(2048)
            except OSError:                     # 收完了，或是 MediaMTX 沒有開
                return
            if data[:2] == SRT_ACK and not group.taken:
                group.taken = mono()
                log.info('接上一支手機，用了 %d 個網路', len(group.links))
            if data[:2] in (SRT_ACK, SRT_BYE):  # 每個網路都送一份：先到的就有用
                for addr in group.links:
                    self._send(data, addr)
            elif group.last:
                self._send(data, group.last.addr)

    # ── 定時 ──

    async def find(self):
        """MediaMTX 在哪裡。"""
        host, port = self.goal.split(':')
        self.to = (await asyncio.get_running_loop().getaddrinfo(host, int(port), family=socket.AF_INET, type=socket.SOCK_DGRAM))[0][4]

    def flush(self):
        """等夠久了的，就算沒有新的封包進來，也要放行。"""
        now = mono()
        for g in self.groups.values():
            for one in g.order.skip(g.links.values(), now, []):
                self._deliver(g, one)
            for x in g.links.values():
                x.lag *= CALM

    def sweep(self):
        now = mono()
        for x in list(self.links.values()):
            x.kbps += (x.size * 8 / 1000 - x.kbps) * .4
            x.size = 0
            if now - x.heard > QUIET:
                del self.links[x.addr], x.group.links[x.addr]
                if x.group.last is x:
                    x.group.last = None
        for g in list(self.groups.values()):
            if not g.links:
                self._drop(g)

    def _drop(self, group):
        if group.taken:
            log.info('一支手機離開了：接上 %d 分鐘，最多同時用了 %d 個網路。%d 個封包裡，有 %d 個沒有等到',
                     (mono() - group.taken) / 60, group.most, group.count, group.order.skipped)
        for addr in group.links:
            del self.links[addr]
        del self.groups[group.id]
        self._shut(group)

    def _shut(self, group):
        if group.line:
            asyncio.get_running_loop().remove_reader(group.line)
            group.line.close()
            group.line = None

    def status(self):
        """{MediaMTX 看到的位址: 每個網路的 kbps}。那是這個容器自己的位址，不是手機的 IP。"""
        now = mono()
        return {'%s:%d' % g.line.getsockname(): [round(x.kbps) for x in g.links.values() if now - x.heard < FAINT] for g in self.groups.values() if g.line and g.taken}

    async def _tell(self, reader, writer):
        with contextlib.suppress(OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 3)
            body = json.dumps({'me': writer.get_extra_info('sockname')[0], 'nets': self.status()}).encode()      # me：MediaMTX 看到聚合的手機，都是從這裡來的
            writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: %d\r\n\r\n' % len(body) + body)
            await writer.drain()
        writer.close()

    async def run(self, host='0.0.0.0', port=PORT, status=STATUS):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setblocking(False)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
        self.sock.bind((host, port))
        asyncio.get_running_loop().add_reader(self.sock, self._outside)
        try:
            async with await asyncio.start_server(self._tell, host, status, limit=4096), asyncio.TaskGroup() as g:
                for work in every(5, self.find), every(.05, self.flush), every(1, self.sweep):
                    g.create_task(work)
        finally:
            for group in list(self.groups.values()):
                self._drop(group)
            asyncio.get_running_loop().remove_reader(self.sock)
            self.sock.close()


async def main(conf):
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    async with asyncio.TaskGroup() as g:
        g.create_task(guard.watch())
        g.create_task(Bond(conf).run())


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s：%(message)s', datefmt='%m/%d %H:%M:%S')
    guard.require()
    with contextlib.suppress(asyncio.CancelledError):
        asyncio.run(main(Conf.load()))

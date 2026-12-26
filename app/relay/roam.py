"""連到一半換了連接埠的 SRT 連線，在這裡認出來，接著交給 MediaMTX。

有的路由器、寬頻業者、加速器，會在直播途中把對外的連接埠換掉。12/26 有一位使用者的電腦，大約每分鐘就換一次。
MediaMTX 用的 SRT 套件認的是位址和連接埠，換了就當成陌生人：10 秒後斷線，重新連上又要好幾秒。
可是每個封包上都寫著這條連線的編號，是 MediaMTX 亂取的，別人猜不到。所以這裡只看 IP 和編號，連接埠換了沒關係，回覆送到最後有聲音的那一個。

平常的連線不經過這裡。隔離規則（guard/guard.nft 第 6 點）看到同一個 IP、同一條連線換了連接埠，才把那個 IP 之後的新連線轉過來。
這裡每 3 秒跟它說一聲「還在」，停了 10 秒，新的連線就照舊直接去 MediaMTX。所以最壞的情況，跟沒有這個程式一樣。

這裡看不到內容：畫面和聲音是加密的，連線碼和 passphrase 也還是由 MediaMTX 檢查。收封包、跟 app 說話的部分在 door.py。
"""
import contextlib
import logging
import time

from .door import BATCH, SRT_BYE, SRT_HELLO, Door, serve
from .guard import gateway

log = logging.getLogger('roam')
mono = time.monotonic
LINES, NEW = 64, 8                              # 最多幾條；同一個 IP 還沒被 MediaMTX 收下的，最多幾條
QUIET, WAITING = 15, 5                          # 秒。這麼久沒有聲音就收掉：已經收下的、還沒收下的
GREETS = 20                                     # 一條連線每秒最多打幾次招呼。正常的每 0.25 秒一次
HERE = 9                                        # 跟隔離規則說「還在」用的埠，那裡沒有人在聽

# SRT 的封包：12–15 是收件人的編號。打招呼的話，36–39 是第幾步，40–43 是寄件人自己的編號
NOBODY = bytes(4)                               # 還不知道對方的編號
HELLO = 64                                      # 打招呼的封包至少這麼長
FIRST, LAST = b'\0\0\0\1', b'\xff' * 4          # 打招呼有兩步。MediaMTX 對第二步回一樣的，就是收下了
REFUSED = range(1000, 1 << 31)                  # 回這些，就是不收


class Line:
    """一條連線。key：對方的 IP，和對方自己的編號。answer：MediaMTX 說收下了的那個封包，裡面有它給的編號。"""
    __slots__ = 'key', 'addr', 'before', 'sock', 'answer', 'heard', 'taken', 'moves', 'since', 'greets'

    def __init__(self, key, addr, now):
        self.key, self.addr, self.before, self.heard = key, addr, None, now     # 現在的位址；上一個位址
        self.sock = self.answer = self.taken = None
        self.since, self.moves, self.greets = now, 0, 0

    def greeting(self, now):
        """又打了一次招呼。太快的話不理它：有人一直送假的，也不能把這裡忙死。"""
        if now - self.since >= 1:
            self.since, self.greets = now, 0
        self.greets += 1
        return self.greets <= GREETS


class Roam(Door):
    TELLS = 'moves'

    def __init__(self, conf):
        super().__init__(conf)
        self.lines, self.known = {}, {}         # {key: Line}；{MediaMTX 給的編號: Line}

    # ── 使用者那一邊 ──

    def got(self, data, addr, now):
        hello = data[12:16] == NOBODY
        line = self._greet(data, addr, now) if hello else self.known.get(data[12:16])
        if not line or addr[0] != line.key[0]:
            return
        if addr != line.addr:
            if addr != line.before:             # 換過去的那一刻，舊的那邊還有幾個在路上，不算又換了一次
                line.moves += 1
            line.addr, line.before = addr, line.addr
        line.heard = now
        if hello and not line.greeting(now):
            return
        if hello and line.answer:               # 已經收下了還在問，就是回答沒有送到。MediaMTX 只回答一次，所以這裡替它再說一次
            if data[36:40] == LAST:
                self._send(line.answer, addr)
            return
        with contextlib.suppress(OSError):
            line.sock.send(data)
        if data[:2] == SRT_BYE:
            self._drop(line)

    def _greet(self, data, addr, now):
        if data[:2] != SRT_HELLO or len(data) < HELLO or not self.to:
            return None
        key = addr[0], data[40:44]
        line = self.lines.get(key)
        if line and line.answer and data[36:40] == FIRST and now - line.taken > WAITING:       # 有的 App 每次都用同一個編號：從頭開始打招呼，就是重新連線
            self._drop(line)
            line = None
        return line or self._admit(key, addr, now)

    def _admit(self, key, addr, now):
        """多收一條。滿了的話，先請還沒被收下、而且一秒沒有聲音的離開：正常的每 0.25 秒就會再打一次招呼。都沒有的話，先不收。"""
        new = [x for x in self.lines.values() if not x.answer]
        mine = [x for x in new if x.key[0] == key[0]]
        if len(mine) >= NEW or len(self.lines) >= LINES:
            old = next((x for x in (mine if len(mine) >= NEW else new) if now - x.heard >= 1), None)
            if not old:
                return None
            self._drop(old)
        line = Line(key, addr, now)
        line.sock = self.line(self._inside, line)
        self.lines[key] = line
        return line

    # ── MediaMTX 那一邊 ──

    def _inside(self, line):
        for _ in range(BATCH):
            try:
                data = line.sock.recv(2048)
            except OSError:                     # 收完了，或是 MediaMTX 沒有開
                return
            self._send(data, line.addr)
            if data[:2] == SRT_BYE:
                return self._drop(line)
            if data[:2] == SRT_HELLO and len(data) >= HELLO:
                if data[36:40] == LAST and not line.answer:
                    line.answer, line.taken = data, mono()
                    self.known[data[40:44]] = line
                    log.info('接著一條連線，現在共 %d 條', len(self.known))
                elif int.from_bytes(data[36:40]) in REFUSED:
                    return self._drop(line)

    # ── 定時 ──

    def works(self):
        return [*super().works(), (3, self.here), (1, self.sweep)]

    def here(self):
        """跟隔離規則說還在。它記下的，就是這個封包從哪裡來。還不知道 MediaMTX 在哪裡的話，先不說。"""
        if self.to:
            self._send(bytes(16), (gateway(), HERE))

    def sweep(self):
        now = mono()
        for x in list(self.lines.values()):
            if now - x.heard > (QUIET if x.answer else WAITING):
                self._drop(x)

    def _drop(self, line):
        del self.lines[line.key]
        if line.answer:
            self.known.pop(line.answer[40:44], None)
            log.info('一條連線結束了：接上 %d 分鐘，中間換了 %d 次連接埠', (mono() - line.taken) / 60, line.moves)
        self.cut(line.sock)

    def close(self):
        for x in list(self.lines.values()):
            self._drop(x)

    def status(self):
        """{MediaMTX 看到的位址: 中間換過幾次連接埠}。那是這個容器自己的位址，不是使用者的 IP。"""
        return {'%s:%d' % x.sock.getsockname(): x.moves for x in self.known.values()}


if __name__ == '__main__':
    serve(Roam, lambda conf: conf.srt_port)     # 跟對外的埠一樣：隔離規則轉過來的時候，只換位址

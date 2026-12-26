"""手機的替身：把一條 SRT 分到幾個網路上送，照 BELABOX 的 srtla_send 挑網路。每個網路自己模擬快慢和斷線。

SRT 的那一端是真的（單元測試用 MediaMTX），這裡只管分開和合起來。
"""
import asyncio
import contextlib
import os
import random
import socket
import time

mono = time.monotonic
ALIVE, ACK, REG1, REG2, REG3, REG_ERR, REG_NGP = (n.to_bytes(2) for n in (0x9000, 0x9100, 0x9200, 0x9201, 0x9202, 0x9210, 0x9211))


class Net:
    """一個網路。ms：單程要多久；jitter：再加上 0 到這麼多毫秒；loss：掉幾 %；down：現在斷了。"""

    def __init__(self, phone, ms, jitter=0, loss=0):
        self.phone, self.ms, self.jitter, self.loss, self.down = phone, ms / 1000, jitter / 1000, loss / 100, False
        self.window, self.flying, self.sent = 20000, {}, 0          # flying：{編號: 送出去的時間}
        self.heard, self.said, self._to, self._back = -9.0, 0.0, 0.0, 0.0
        self.open()

    def open(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setblocking(False)
        self.sock.connect(self.phone.to)
        asyncio.get_running_loop().add_reader(self.sock, self._read)

    def close(self):
        asyncio.get_running_loop().remove_reader(self.sock)
        self.sock.close()

    def move(self):
        """換了一個位址，例如離開 Wi-Fi 又連回來。"""
        self.close()
        self.open()
        self.heard = -9.0

    def send(self, data):
        self.said = mono()
        if not self.down and random.random() >= self.loss:          # 同一個網路裡不會亂：時間一定比上一個晚
            self._to = max(self._to + 1e-6, mono() + self.ms + random.random() ** 3 * self.jitter)
            asyncio.get_running_loop().call_at(self._to, self._out, self.sock, data)

    def _out(self, sock, data):
        with contextlib.suppress(OSError):
            sock.send(data)

    def _read(self):
        with contextlib.suppress(OSError):
            while True:
                data = self.sock.recv(2048)
                if not self.down:
                    self._back = max(self._back + 1e-6, mono() + self.ms)
                    asyncio.get_running_loop().call_at(self._back, self.phone.back, self, data)


class Phone:
    """port：SRT 那一端連過來的地方。to：接收端的位址。nets：每個網路的樣子。"""

    def __init__(self, port, to, *nets):
        self.to, self.id, self.asking, self.quiet, self.far, self.naks, self.wrong = to, os.urandom(256), None, 0.0, None, 0, []
        self.nets = [Net(self, **n) for n in nets]
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setblocking(False)
        self.sock.bind(('127.0.0.1', port))
        asyncio.get_running_loop().add_reader(self.sock, self._up)
        self.task = asyncio.create_task(self._run())

    def close(self):
        self.task.cancel()
        asyncio.get_running_loop().remove_reader(self.sock)
        self.sock.close()
        for n in self.nets:
            n.close()

    def up(self):
        return [n for n in self.nets if mono() - n.heard < 4]

    def _up(self):
        with contextlib.suppress(OSError):
            while True:
                data, self.far = self.sock.recvfrom(2048)
                if (n := max(self.up(), key=lambda n: n.window // (len(n.flying) + 1), default=None)):
                    n.send(data)
                    if data[0] < 0x80:
                        n.sent += 1
                        n.flying[int.from_bytes(data[:4])] = mono()

    def back(self, net, data):
        kind = data[:2]
        if kind == REG_NGP:
            if not self.up() and not self.asking and mono() > self.quiet:
                self.asking, self.quiet = net, mono() + 4
                net.send(REG1 + self.id)
        elif kind == REG2:
            if self.asking is net and data[2:130] == self.id[:128]:
                self.id, self.asking = data[2:258], None
                for n in self.nets:
                    n.send(REG2 + self.id)
        elif kind == REG_ERR:
            self.wrong.append('REG_ERR')
        else:
            net.heard = mono()
            if kind == ACK:
                for i in range(4, 44, 4):
                    k = int.from_bytes(data[i:i + 4])
                    for n in self.nets:
                        if n.flying.pop(k, None) is not None and len(n.flying) * 1000 > n.window:
                            n.window += 29
                        n.window = min(n.window + 1, 60000)
            elif kind not in (REG3, ALIVE) and self.far:
                self._srt(kind, data)
                with contextlib.suppress(OSError):
                    self.sock.sendto(data, self.far)

    def _srt(self, kind, data):
        """MediaMTX 說的：收到哪裡了、少了哪幾個。被要求重送的那個網路，要扣分。"""
        if kind == b'\x80\x02':
            upto = int.from_bytes(data[16:20])
            for n in self.nets:
                n.flying = {k: t for k, t in n.flying.items() if k >= upto}
        elif kind == b'\x80\x03':
            self.naks += 1
            words = [int.from_bytes(data[i:i + 4]) for i in range(16, len(data), 4)]
            while words:
                a = words.pop(0)
                for k in range(a & 0x7fffffff, (words.pop(0) if a >> 31 else a) + 1):
                    for n in self.nets:
                        if n.flying.pop(k, None) is not None:
                            n.window = max(1000, n.window - 100)

    async def _run(self):
        while True:
            for n in self.nets:
                if mono() - n.heard >= 4:                           # 沒有回應：重新註冊
                    n.window, n.flying = 20000, {}
                    if self.asking and mono() > self.quiet:
                        self.asking = None
                    n.send((REG1 if self.asking is n else REG2) + self.id)
                elif mono() - n.said >= 1:
                    n.send(ALIVE)
            await asyncio.sleep(.2)

"""對外收 UDP 的程式（bond、roam）共用的部分：收封包、知道 MediaMTX 在哪裡、告訴 app 現在怎麼樣。

各自一個容器：每個封包都要處理，所以不跟帳號和金鑰放在一起。app 忙不過來的時候，直播也不能斷。
"""
import asyncio
import contextlib
import json
import logging
import signal
import socket
import time

from . import guard
from .conf import Conf
from .loop import every

mono = time.monotonic
STATUS = 8000                                   # 給 app 問的
BATCH = 64                                      # 一次最多處理幾個封包，再輪到別的事
SRT_HELLO, SRT_ACK, SRT_BYE = b'\x80\x00', b'\x80\x02', b'\x80\x05'


class Door:
    TELLS = ''                                  # status() 說的是什麼

    def __init__(self, conf):
        self.goal, self.to, self.sock = conf.srt_in, None, None

    def got(self, data, addr, now):
        """外面送來一個封包。"""
        raise NotImplementedError

    def works(self):
        """定時要做的：[(幾秒一次, 做什麼)]。"""
        return [(5, self.find)]

    def close(self):
        """結束之前，把每一條都收掉。"""

    def status(self):
        """{MediaMTX 看到的位址: 要說的}。那是這個容器自己的位址，不是使用者的 IP。"""
        return {}

    def _outside(self):
        now = mono()
        for _ in range(BATCH):
            try:
                data, addr = self.sock.recvfrom(2048)
            except OSError:                     # 收完了
                return
            self.got(data, addr, now)

    def _send(self, data, addr):
        with contextlib.suppress(OSError):      # 送不出去就算了：該重送的，手機和 MediaMTX 會自己重送
            self.sock.sendto(data, addr)

    def line(self, work, *args):
        """開一條往 MediaMTX 的，它有東西送來就做 work。"""
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setblocking(False)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)              # 送給電腦的畫面，一格就有好幾百個封包同時到
        s.connect(self.to)
        asyncio.get_running_loop().add_reader(s, work, *args)
        return s

    @staticmethod
    def cut(s):
        asyncio.get_running_loop().remove_reader(s)
        s.close()

    async def find(self):
        """MediaMTX 在哪裡。"""
        host, port = self.goal.split(':')
        self.to = (await asyncio.get_running_loop().getaddrinfo(host, int(port), family=socket.AF_INET, type=socket.SOCK_DGRAM))[0][4]

    async def _tell(self, reader, writer):
        with contextlib.suppress(OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 3)
            body = json.dumps({'me': writer.get_extra_info('sockname')[0], self.TELLS: self.status()}).encode()      # me：從這裡過去的，MediaMTX 看到的都是這個位址
            writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: %d\r\n\r\n' % len(body) + body)
            await writer.drain()
        writer.close()

    async def run(self, host, port, status=STATUS):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setblocking(False)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
        self.sock.bind((host, port))
        asyncio.get_running_loop().add_reader(self.sock, self._outside)
        try:
            async with await asyncio.start_server(self._tell, host, status, limit=4096), asyncio.TaskGroup() as g:
                for work in self.works():
                    g.create_task(every(*work))
        finally:
            self.close()
            asyncio.get_running_loop().remove_reader(self.sock)
            self.sock.close()


def serve(kind, port):
    """容器一啟動就做這個。port 要看設定才知道。"""
    async def work():
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
        conf = Conf.load()
        async with asyncio.TaskGroup() as g:
            g.create_task(guard.watch())
            g.create_task(kind(conf).run('0.0.0.0', port(conf)))

    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s：%(message)s', datefmt='%m/%d %H:%M:%S')
    guard.require()
    with contextlib.suppress(asyncio.CancelledError):
        asyncio.run(work())

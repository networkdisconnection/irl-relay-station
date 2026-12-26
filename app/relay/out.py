"""送往 Twitch 的最後一段：內容照樣轉送，只有真的下播時，替 MediaMTX 說一聲「結束了」。

MediaMTX 停止轉推時只會把連線關掉（1.23.0 和目前的 main 都是）。Twitch 會當成斷線，讓觀眾再看大約 90 秒的等待畫面，
直播也晚 90 秒才結束。OBS 和 ffmpeg 停止時會先送 FCUnpublish 和 deleteStream，所以馬上就結束。

怎麼知道是真的下播：看 MediaMTX 的設定檔裡還有沒有這把金鑰。下播時一定是先換好設定檔，MediaMTX 才會關掉連線。
設定檔裡還有的話，就是當掉、重開或網路有問題，那時候什麼都不說，讓 Twitch 等它連回來。

自己一個容器：app 當掉或忙不過來的時候，直播不能斷。
"""
import asyncio
import contextlib
import logging
import signal
import socket
import ssl
import struct
from urllib.parse import urlsplit

from . import guard
from .conf import Conf

log = logging.getLogger('out')
PORT = 1935
HELLO = 1 + 1536 + 1536          # 握手時，推流的那一邊一共送這麼多
STALL = 10                       # 這麼久連不上、送不出去，就當作斷了
SET_SIZE, COMMAND = 1, 20        # 訊息的種類：改變 chunk 的大小、AMF0 的指令


class Stream:
    """一個 chunk stream 上一次的樣子。後面的 chunk 會省略跟它一樣的部分。"""

    def __init__(self):
        self.length = self.kind = self.left = self.id = 0
        self.long, self.body = False, bytearray()


class Sent:
    """推流的那一邊送出來的東西（RTMP 規格第 5 章）。

    feed() 收進去，回傳可以往外送的：只到最後一個完整的 chunk，所以任何時候都能在後面接上自己的指令。
    內容不改，只有連線時說的網址例外：MediaMTX 以為對方是 out，要換成 Twitch 的。
    萬一看不懂，之後就原封不動地送，只是沒辦法正式結束。直播不能因為這裡斷掉。
    """

    def __init__(self, url):
        self.url, self.key, self.id = url, None, 1
        self._buf, self._hello, self._size, self._last = bytearray(), HELLO, 128, {}

    def feed(self, data):
        self._buf += data
        at = min(self._hello, len(self._buf))
        self._hello -= at
        out = self._buf[:at]
        try:
            while not self._hello and (one := self._chunk(at)):
                end, new = one
                out += self._buf[at:end] if new is None else new
                at = end
        except ValueError as e:
            log.error('看不懂 MediaMTX 送來的內容，原封不動地送：%s', e)
            out += self._buf[at:]
            self.feed, self.key = bytes, None
            return bytes(out)
        del self._buf[:at]
        return bytes(out)

    def _chunk(self, at):
        """從 at 開始的那一個 chunk：(到哪裡結束, 要換成什麼)。還沒收完整就是 None，等下一次再從頭看。"""
        b, n = self._buf, len(self._buf)
        if n < at + 1:
            return None
        kind, cs, p = b[at] >> 6, b[at] & 63, at + 1
        if cs < 2:                                # 編號大的寫在後面 1 或 2 個位元組
            p += cs + 1
            cs = bytes(b[at:p])[1:] or cs
        head = p
        p += (11, 7, 3, 0)[kind]
        if n < p:
            return None
        s = self._last.get(cs) or Stream()
        if kind == 3 and cs not in self._last:
            raise ValueError('第一個 chunk 不完整')
        length = int.from_bytes(b[head + 3:head + 6]) if kind < 2 else s.length
        long = b[head:head + 3] == b'\xff\xff\xff' if kind < 3 else s.long
        p += 4 if long else 0
        left = s.left or length                   # 一則訊息沒送完，接下來的都是它的
        end = p + min(left, self._size)
        if n < end:
            return None
        s.length, s.long, s.left = length, long, left - (end - p)
        if kind < 2:
            s.kind = b[head + 6]
        if kind == 0:
            s.id = int.from_bytes(b[head + 7:head + 11], 'little')
        self._last[cs] = s
        if s.kind not in (SET_SIZE, COMMAND):
            return end, None
        s.body += b[p:end]
        if s.left:
            return end, None
        body, s.body = bytes(s.body), bytearray()
        if s.kind == SET_SIZE:
            self._size = int.from_bytes(body[:4])
            if not 0 < self._size <= 1 << 20:     # 太大的話，會為了等一個完整的 chunk，一直不往外送
                raise ValueError('chunk 的大小不合理')
        elif body.startswith(text('publish')):
            self.key, self.id = _text(body, len(text('publish')) + 9 + 1), s.id
        elif body.startswith(text('connect')) and kind == 0 and len(body) == end - p:
            body = _swap(body, self.url)
            return end, b[at:head + 3] + len(body).to_bytes(3) + b[head + 6:p] + body
        return end, None

    def bye(self):
        """正式結束。OBS 和 ffmpeg 停止時也是送這兩個。"""
        return self._order('FCUnpublish', 6, text(self.key)) + self._order('deleteStream', 7, b'\0' + struct.pack('>d', self.id))

    def _order(self, name, n, what):
        body = text(name) + b'\0' + struct.pack('>d', n) + b'\5' + what
        parts = [body[i:i + self._size] for i in range(0, len(body), self._size)]
        return b'\3' + bytes(3) + len(body).to_bytes(3) + bytes([COMMAND]) + bytes(4) + b'\xc3'.join(parts)


def text(s):
    """AMF0 的字串。"""
    return b'\2' + len(s.encode()).to_bytes(2) + s.encode()


def _text(b, at):
    if b[at:at + 1] != b'\2':
        raise ValueError('publish 後面不是名稱')
    return b[at + 3:at + 3 + int.from_bytes(b[at + 1:at + 3])].decode()


def _swap(body, url):
    """把 connect 裡的 tcUrl 換掉。沒有這一項就不動。"""
    mark = b'\0\5tcUrl\2'
    at = body.find(mark) + len(mark)
    if at < len(mark):
        return body
    end = at + 2 + int.from_bytes(body[at:at + 2])
    return body[:at] + text(url)[1:] + body[end:]


class Near(asyncio.Protocol):
    """MediaMTX 那一條。三個人同時直播，一秒要轉送兩百多次，所以不用 streams，CPU 可以少四分之一。"""

    def __init__(self, out):
        self.out, self.sent, self.far, self.first, self.full = out, Sent(out.conf.ingest), None, b'', False
        self.gone = asyncio.get_running_loop().create_future()

    def connection_made(self, line):
        self.line = line

    def data_received(self, data):
        if self.far:
            self.far.line.write(self.sent.feed(data))
        else:                                     # 等它說話才往外連：健康檢查只是連一下就走
            self.first = data
            self.line.pause_reading()
            self.out.spawn(self.out.serve(self))

    def start(self, far):
        self.far = far
        far.line.write(self.sent.feed(self.first))
        self.line.resume_reading()

    def pause_writing(self):
        self.full = True

    def resume_writing(self):
        self.full = False

    def connection_lost(self, why):
        self.gone.set_result(why)


class Far(asyncio.Protocol):
    """Twitch 那一條。塞住的時候，叫 MediaMTX 那一條先不要讀；塞太久就當作斷了。"""

    def __init__(self, near):
        self.near, self.timer, self.gone = near, None, asyncio.get_running_loop().create_future()

    def connection_made(self, line):
        self.line = line

    def data_received(self, data):
        if not self.near.full:                    # MediaMTX 開始推流之後就不讀了，塞滿了就不再給
            self.near.line.write(data)

    def pause_writing(self):
        self.near.line.pause_reading()
        self.timer = asyncio.get_running_loop().call_later(STALL, self.line.abort)

    def resume_writing(self):
        self.timer.cancel()
        self.near.line.resume_reading()

    def connection_lost(self, why):
        if self.timer:
            self.timer.cancel()
        self.gone.set_result(why)


class Out:
    def __init__(self, conf):
        self.conf, self.url, self.tasks = conf, urlsplit(conf.ingest), set()
        self.tls = {'ssl': ssl.create_default_context(), 'ssl_shutdown_timeout': 3} if self.url.scheme == 'rtmps' else {}

    def spawn(self, work):
        task = asyncio.ensure_future(work)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def ended(self, key):
        """設定檔裡已經沒有這把金鑰了，就是真的下播。讀不到設定檔的話不能亂說。"""
        try:
            return f'#{key}"' not in (self.conf.mtx / 'mediamtx.yml').read_text()
        except OSError:
            return False

    async def serve(self, near):
        """MediaMTX 連進來一次，就往 Twitch 連一次。哪一邊斷了，另一邊也關掉，MediaMTX 會自己重來。"""
        loop, far = asyncio.get_running_loop(), None
        try:
            async with asyncio.timeout(STALL):
                # 只問 IPv4：容器沒有 IPv6，而且有的 DNS 對 IPv6 回答得不對，連 IPv4 也會查不到
                _, far = await loop.create_connection(lambda: Far(near), self.url.hostname, self.url.port or (443 if self.tls else 1935),
                                                      family=socket.AF_INET, **self.tls)
            log.info('連上 Twitch')
            near.start(far)
            await asyncio.wait((near.gone, far.gone), return_when=asyncio.FIRST_COMPLETED)
            if far.gone.done():
                log.warning('跟 Twitch 的連線斷了')
            elif near.sent.key and self.ended(near.sent.key):
                far.line.write(near.sent.bye())
                log.info('下播，已經告訴 Twitch')
            else:
                log.warning('MediaMTX 那一邊斷了，不是下播')
        except (OSError, TimeoutError) as e:
            log.warning('連不上 Twitch：%s', type(e).__name__)
        finally:
            near.line.close()
            if far:
                far.line.close()                  # 會先把還沒送出去的送完
                await asyncio.wait((far.gone,), timeout=5)
                far.line.abort()

    async def run(self, host='0.0.0.0', port=PORT):
        server = await asyncio.get_running_loop().create_server(lambda: Near(self), host, port)
        async with server:
            await server.serve_forever()


async def main(conf):
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    async with asyncio.TaskGroup() as g:
        g.create_task(guard.watch())
        g.create_task(Out(conf).run())


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s：%(message)s', datefmt='%m/%d %H:%M:%S')
    guard.require()
    with contextlib.suppress(asyncio.CancelledError):
        asyncio.run(main(Conf.load()))

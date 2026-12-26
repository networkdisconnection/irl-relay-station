"""送往 Twitch 的最後一段。兩端都是真的 MediaMTX：一邊當中繼站，一邊當 Twitch。

Twitch 那一邊的 log 看得出來是怎麼結束的：stream unpublished＝有正式說結束；EOF＝線直接斷了。
"""
import asyncio
import contextlib
import random
import socket
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from relay import out
from relay.conf import Conf
from relay.out import Out, Sent, text

KEY = 'live_123_AbCd'                                # 假的。gitleaks:allow
URL = 'rtmps://ingest.example.com/app'


def number(n):
    return b'\0' + struct.pack('>d', n)


def message(size, cs, kind, body, stream=0, at=0):
    """一則訊息，照 chunk 的大小切開。時間很大的話，每一段都要再寫一次。"""
    late = at >= 0xffffff
    head, more = bytes([cs]) if cs < 64 else bytes([0, cs - 64]), bytes([0xc0 | cs]) if cs < 64 else bytes([0xc0, cs - 64])
    extra = at.to_bytes(4) if late else b''
    parts = [body[i:i + size] for i in range(0, len(body), size)] or [b'']
    return head + min(at, 0xffffff).to_bytes(3) + len(body).to_bytes(3) + bytes([kind]) + stream.to_bytes(4, 'little') + extra + (more + extra).join(parts)


def broadcast(url, size=4096):
    """推流的那一邊會送的：握手、指令、畫面和聲音。"""
    start = [bytes([3]) + random.randbytes(3072), message(128, 2, 1, size.to_bytes(4)),
             message(size, 3, 20, text('connect') + number(1) + b'\3\0\3app' + text('app') + b'\0\5tcUrl' + text(url) + b'\0\0\t'),
             message(size, 3, 20, text('releaseStream') + number(2) + b'\5' + text(KEY)),
             message(size, 4, 20, text('publish') + number(5) + b'\5' + text(KEY) + text('live'), stream=1)]
    media = [message(size, random.choice((5, 6, 90)), random.choice((8, 9)), random.randbytes(random.randrange(0, 20000)), 1, at)
             for at in (0, 40, 80, 0xfffffe, 0xffffff, 0x1000005)]
    return start, media


def orders(data):
    """資料裡的指令，照順序。"""
    names = 'connect', 'releaseStream', 'publish', 'FCUnpublish', 'deleteStream'
    return [n for _, n in sorted((data.find(text(n)), n) for n in names if text(n) in data)]


class Chunks(unittest.TestCase):
    def split(self, data):
        while data:
            n = random.choice((1, 2, 7, 11, 500, 5000))
            yield data[:n]
            data = data[n:]

    def test_nothing_but_the_address_changes(self):
        for size in 128, 4096, 65536:
            random.seed(size)
            (hello, bigger, connect, *more), media = broadcast('rtmp://out:1935/app', size)
            sent = Sent(URL)
            got = b''.join(map(sent.feed, self.split(b''.join([hello, bigger, connect, *more, *media]))))
            new = connect.replace(text('rtmp://out:1935/app'), text(URL))
            self.assertIn(text(URL), got)
            self.assertEqual(got[len(hello + bigger) + 12:], (new + b''.join(more + media))[12:])          # 前 12 個是標頭，裡面的長度也會變
            self.assertEqual((sent.key, sent.id), (KEY, 1))

    def test_same_address_is_the_same_bytes(self):
        start, media = broadcast(URL)
        everything = b''.join(start + media)
        self.assertEqual(b''.join(map(Sent(URL).feed, self.split(everything))), everything)

    def test_a_half_sent_frame_is_not_sent(self):
        start, media = broadcast(URL)
        sent, half = Sent(URL), message(4096, 6, 9, bytes(3000), 1, 200)
        got = sent.feed(b''.join(start + media) + half[:-1])
        self.assertEqual(got, b''.join(start + media))
        self.assertEqual(orders(got + sent.bye())[-2:], ['FCUnpublish', 'deleteStream'])

    def test_goodbye(self):
        start, _ = broadcast(URL)
        sent = Sent(URL)
        sent.feed(b''.join(start))
        body = text('FCUnpublish') + number(6) + b'\5' + text(KEY)
        last = text('deleteStream') + number(7) + b'\5' + number(1)
        self.assertEqual(sent.bye(), message(4096, 3, 20, body) + message(4096, 3, 20, last))

    def test_never_holds_back_what_it_does_not_understand(self):
        start, media = broadcast(URL)
        for odd in b'\xc9' + bytes(300), message(4096, 2, 1, b'\x7f\xff\xff\xff'):       # 沒頭沒尾的、大小很離譜的
            sent = Sent(URL)
            with self.assertLogs('out', 'ERROR'):
                got = sent.feed(b''.join(start) + odd)
            got += b''.join(map(sent.feed, media))
            self.assertEqual(got, b''.join(start) + odd + b''.join(media))
            self.assertIsNone(sent.key)


class Stuck(unittest.IsolatedAsyncioTestCase):
    """Twitch 連得上，可是不收東西。"""

    async def test_gives_up_instead_of_piling_up(self):
        async def deaf(_, w):
            w.transport.pause_reading()
            await asyncio.sleep(60)

        twitch = await asyncio.start_server(deaf, '127.0.0.1', 11935)
        self.addCleanup(twitch.close)
        with mock.patch.object(out, 'STALL', 2), self.assertLogs('out', 'INFO') as logs:
            mine = asyncio.create_task(Out(Conf(mtx=Path('/nowhere'), ingest='rtmp://127.0.0.1:11935/app')).run('127.0.0.1', 11936))
            self.addCleanup(mine.cancel)
            await asyncio.sleep(.1)
            r, w = await asyncio.open_connection('127.0.0.1', 11936)
            sent, frame = 0, message(4096, 6, 9, bytes(60000), 1)
            w.write(b''.join(broadcast(URL)[0]))
            with contextlib.suppress(ConnectionError):
                async with asyncio.timeout(10):
                    while not r.at_eof():
                        w.write(frame)
                        await w.drain()
                        sent += len(frame)
            await asyncio.sleep(.1)
        self.assertIn('跟 Twitch 的連線斷了', logs.output[-1])
        self.assertLess(sent, 40e6)                                    # 塞住之後就不再收，不會一直堆在記憶體裡


class Lookup(unittest.IsolatedAsyncioTestCase):
    async def test_asks_for_ipv4_only(self):
        """有的 DNS 對 IPv6 回答「沒有這個名稱」，兩種一起問的話，連 IPv4 也查不到（musl）。容器本來就沒有 IPv6。"""
        near = mock.Mock()
        with mock.patch.object(asyncio.get_running_loop(), 'getaddrinfo', side_effect=OSError) as ask, self.assertLogs('out', 'WARNING'):
            await Out(Conf(mtx=Path('/nowhere'), ingest='rtmp://ingest.example.com/app')).serve(near)
        self.assertEqual(ask.call_args.kwargs['family'], socket.AF_INET)
        near.line.close.assert_called_once()                           # MediaMTX 那一條也要關掉，它才會重來


class Real(unittest.IsolatedAsyncioTestCase):
    """真的 MediaMTX 送、真的 MediaMTX 收。"""

    async def asyncSetUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        self.conf = Conf(mtx=self.dir, ingest='rtmp://127.0.0.1:11935/app')
        self.server = asyncio.create_task(Out(self.conf).run('127.0.0.1', 11936))
        self.twitch = self.start('twitch', 'rtmp: true\nrtmpAddress: 127.0.0.1:11935\npaths:\n  all_others:\n')
        await self.wait('twitch', 'started with listener')
        self.relay = self.start('mediamtx', self.on)
        await self.wait('twitch', f"is publishing to path 'app/{KEY}'")

    async def asyncTearDown(self):
        self.server.cancel()
        for p in self.twitch, self.relay:
            p.kill()
            p.wait()
        await asyncio.sleep(.1)

    COMMON = 'logDestinations: [stdout]\nrtsp: false\nhls: false\nwebrtc: false\nmoq: false\nsrt: false\n'
    off = 'rtmp: false\npaths:\n  out/x:\n    alwaysAvailable: true\n    alwaysAvailableFile: /cards/offline-landscape.mp4\n'
    on = off + f'    forward:\n      - dest: "rtmp://127.0.0.1:11936/app#{KEY}"\n'

    def start(self, name, text):
        (self.dir / f'{name}.yml').write_text(self.COMMON + text)
        with open(self.dir / f'{name}.log', 'ab') as f:
            return subprocess.Popen(['mediamtx', self.dir / f'{name}.yml'], stdout=f, stderr=f)

    async def wait(self, name, what, times=1, secs=15):
        for _ in range(secs * 20):
            log = (self.dir / f'{name}.log').read_text()
            if log.count(what) >= times:
                return log
            await asyncio.sleep(.05)
        self.fail(f'{name} 一直沒有出現「{what}」：\n{log[-1500:]}')

    async def test_stopping_says_goodbye(self):
        with self.assertLogs('out', 'INFO') as logs:
            new = self.dir / 'new.yml'
            new.write_text(self.COMMON + self.off)
            new.replace(self.dir / 'mediamtx.yml')
            log = await self.wait('twitch', ' closed: ')
        self.assertIn('closed: stream unpublished', log)
        self.assertIn('下播，已經告訴 Twitch', logs.output[-1])
        self.assertNotIn(KEY, ''.join(logs.output))

    async def test_a_crash_says_nothing_and_comes_back(self):
        with self.assertLogs('out', 'INFO'):
            self.relay.kill()
            self.relay.wait()
            log = await self.wait('twitch', ' closed: ')
        self.assertIn('closed: EOF', log)                              # 斷線：Twitch 會等它連回來
        self.relay = self.start('mediamtx', self.on)
        await self.wait('twitch', f"is publishing to path 'app/{KEY}'", 2)

    async def test_twitch_hangs_up(self):
        self.twitch.kill()
        self.twitch.wait()
        self.twitch = self.start('twitch', (self.dir / 'twitch.yml').read_text().removeprefix(self.COMMON))
        await self.wait('twitch', f"is publishing to path 'app/{KEY}'", 2)       # MediaMTX 5 秒後自己重來

    async def test_nobody_home(self):
        self.twitch.kill()
        self.twitch.wait()
        with self.assertLogs('out', 'WARNING') as logs:
            await asyncio.sleep(7)
        self.assertTrue(any('連不上 Twitch' in x for x in logs.output), logs.output)
        self.assertFalse(self.server.done())

    async def test_health_check_does_not_call_twitch(self):
        before = (self.dir / 'twitch.log').read_text().count('opened')
        _, w = await asyncio.open_connection('127.0.0.1', 11936)
        w.close()
        await w.wait_closed()
        await asyncio.sleep(.5)
        self.assertEqual((self.dir / 'twitch.log').read_text().count('opened'), before)

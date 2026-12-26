"""使用者自己的「馬上回來」圖片。

瀏覽器先把圖片畫成固定的大小，送來的是畫素，不是圖檔。app 沒有 ffmpeg，所以由 cards 那個容器（scripts/cards.sh）
做成 2 秒的影片。影片存在使用者自己的資料庫，備份和還原才會跟著走；另外放一份在設定檔旁邊，給 MediaMTX 讀。

設定檔寫的影片不見了，或讀不懂，MediaMTX 會整個結束，所有人都斷線，重開之後還是一樣。所以：
換上去之前，先用同一版的 MediaMTX 播一遍；還在用的影片不刪；檔案不見了，一分鐘內補回去。
"""
import asyncio
import logging
import os
import secrets
import tempfile
import time
import zlib
from pathlib import Path

import aiohttp

from .errors import Refused
from .loop import where

log = logging.getLogger('cards')
SIZES = {'landscape': (1920, 1080), 'portrait': (1080, 1920)}
BYTES = 1920 * 1080 * 3 // 2       # yuv420p，橫的直的一樣多
TRY = """\
logLevel: error
api: true
apiAddress: 127.0.0.1:9777
rtsp: false
rtmp: false
hls: false
webrtc: false
moq: false
srt: false
paths: {try: {alwaysAvailable: true, alwaysAvailableFile: FILE}}
"""


def unpack(data):
    """瀏覽器送來的畫素，可能用 gzip 壓過。長度不對就是 None。最多只解到剛好的長度，不會被撐爆。"""
    if data[:2] == b'\x1f\x8b':
        try:
            data = zlib.decompressobj(wbits=31).decompress(data, BYTES + 1)
        except zlib.error:
            return None
    return data if len(data) == BYTES else None


async def play(video):
    """用同一版的 MediaMTX 真的播一遍，回傳畫面和聲音的格式。讀不懂，或播到一半就結束，是 None。"""
    with tempfile.TemporaryDirectory() as d:
        file, conf, out = Path(d, 'card.mp4'), Path(d, 'try.yml'), None
        file.write_bytes(video)
        conf.write_text(TRY.replace('FILE', str(file)))
        p = await asyncio.create_subprocess_exec('mediamtx', str(conf), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as http:
                until = time.monotonic() + 15
                while not out and p.returncode is None and time.monotonic() < until:
                    await asyncio.sleep(.2)
                    try:
                        async with http.get('http://127.0.0.1:9777/v3/paths/get/try') as r:
                            tracks = (await r.json(content_type=None)).get('tracks2') or []
                        out = [(t['codec'], *(v for k, v in t['codecProps'].items() if k in ('width', 'height', 'sampleRate', 'channelCount'))) for t in tracks]
                    except (aiohttp.ClientError, TimeoutError, ValueError):
                        pass
            await asyncio.sleep(2.5)                  # 影片 2 秒，至少從頭播到尾一次
            return out if p.returncode is None else None
        finally:
            if p.returncode is None:
                p.kill()
            await p.wait()


class Cards:
    WAIT = 65                      # cards.sh 自己最多做 60 秒
    SPARE = 120                    # 沒有人用的影片，過這麼久才刪

    def __init__(self, conf, store):
        self.conf, self.store, self._dir, self._work = conf, store, conf.mtx / 'cards', conf.work
        self._one, self._spare = asyncio.Lock(), {}

    async def make(self, shape, pixels):
        """做成影片和一張縮圖，並且確認 MediaMTX 播得出來。一次只做一張。"""
        size = SIZES[shape]
        async with self._one:
            video, small = await self._draw(size, pixels)
            if await play(video) != [('H264', *size), ('MPEG-4 Audio', 48000, 2)]:
                log.error('做好的影片，MediaMTX 播不出來')
                raise Refused('nocard', 503)
            return video, small

    async def _draw(self, size, pixels):
        name = secrets.token_hex(8)
        out, bad = self._work / f'{name}.mp4', self._work / f'{name}.bad'
        try:
            ask = os.open(self._work / 'ask', os.O_WRONLY | os.O_NONBLOCK)       # cards.sh 沒有在等的話，這裡就會失敗
        except OSError as e:
            log.error('做圖片的程式沒有在跑：%s', where(e))
            raise Refused('nocard', 503) from None
        try:
            for f in self._work.glob('*.*'):             # 上次做到一半就重開的話，會留下來
                f.unlink(missing_ok=True)
            (self._work / f'{name}.yuv').write_bytes(pixels)
            os.write(ask, f'{name} {size[0]}x{size[1]}\n'.encode())
            until = time.monotonic() + self.WAIT
            while not out.exists():
                if bad.exists() or time.monotonic() > until:
                    log.error('圖片做不出來')
                    raise Refused('nocard', 503)
                await asyncio.sleep(.1)
            return out.read_bytes(), out.with_suffix('.jpg').read_bytes()
        finally:
            os.close(ask)
            for f in self._work.glob(f'{name}.*'):
                f.unlink(missing_ok=True)

    def keep(self, uid, shape, video, small):
        """存起來。設定檔重新產生之後，觀眾看到的就是這一張。"""
        db = self.store.user(uid)
        with db.tx():
            self.drop(uid)
            db.run("INSERT INTO settings VALUES('card.mp4',?),('card.jpg',?)", video, small)
            self.store.keep(uid, 'card', {'name': secrets.token_hex(8), 'shape': shape})

    def drop(self, uid):
        """改回內建的畫面。"""
        self.store.user(uid).run("DELETE FROM settings WHERE k IN ('card','card.mp4','card.jpg')")

    def small(self, uid):
        return self.store.user(uid).val("SELECT v FROM settings WHERE k='card.jpg'")

    def place(self):
        """資料庫裡有、資料夾裡沒有的影片，補上去。回傳每個人的影片在哪裡。一個人的出了問題，就先用內建的，不影響別人。"""
        out = {}
        for uid in self.store.uids():
            try:
                own = self.store.setting(uid, 'card')
                if own:
                    out[uid] = self._put(uid, self._dir / f"{own['name']}.mp4")
            except Exception as e:
                log.error('自己的圖片沒有放好：%s', where(e))
        return out

    def _put(self, uid, file):
        if not file.exists():
            self._dir.mkdir(mode=0o700, exist_ok=True)
            part = file.with_suffix('.part')
            with open(part, 'wb') as f:
                f.write(self.store.user(uid).val("SELECT v FROM settings WHERE k='card.mp4'"))
                f.flush()
                os.fsync(f.fileno())
            os.replace(part, file)
        return file

    def tidy(self, live):
        """每分鐘：補上不見的，刪掉已經沒有人用的。live：現在的設定檔生效了。還沒生效時不刪，MediaMTX 可能還在讀舊的那一個。"""
        own, t = set(self.place().values()), time.monotonic()
        text = (self.conf.mtx / 'mediamtx.yml').read_text() if live else ''
        spare = [f for f in self._dir.glob('*') if live and f not in own and f'{f}\n' not in text]
        self._spare = {f: self._spare.get(f, t) for f in spare}
        for f, since in self._spare.items():
            if t - since >= self.SPARE:
                f.unlink(missing_ok=True)

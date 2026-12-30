"""不用登入、拿一把碼進來的三種東西：OBS 控制頁、浮層、手機定位。每一把只對應一個人，而且只能做那一件事。

碼放在網址的 # 後面，不會送到伺服器；頁面讀出來之後，放進 WebSocket 的第一則訊息或 POST 的內容。
關掉的代號：4000＝太久沒說是誰；4001＝這把碼不能用了；4002＝有另一個控制頁接手，舊的不要再連回來；4003＝這個人開太多浮層。
"""
import base64
import time

from aiohttp import WSMsgType, web

from .errors import Refused
from .live import apart
from .obs import AUTO, Obs

CHECK = 5            # 控制頁：每幾秒確認一次這把碼還能用
TICK = 1             # 浮層：最快多久更新一次
BEAT = 15            # 浮層：畫面沒變，也隔這麼久送一次。那邊才分得出「沒變」和「斷線了」
mono = time.monotonic


def clock():
    return int(time.time() * 1000)


class Devices:
    def __init__(self, store, accounts, engine, overlay, places):
        self.store, self.accounts, self.engine, self.overlay, self.places = store, accounts, engine, overlay, places
        self._agents, self._overlays = {}, {}

    def add_to(self, router, same_origin, build):
        self._same_origin, self._build = same_origin, build
        router.add_get('/ws/agent', self.agent)
        router.add_get('/ws/o', self.screen)
        router.add_post('/api/o', self.look)
        router.add_post('/loc', self.locate)

    async def _enter(self, request, kind):
        """第一則訊息要是對的碼。回傳 (連線, 那把碼)；不對就關掉。"""
        self._same_origin(request)
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=32 * 1024)
        await ws.prepare(request)
        try:
            first = await ws.receive_json(timeout=10)
            return ws, self.accounts.by_key(kind, first.get('code', '') if isinstance(first, dict) else '')
        except TimeoutError:
            await ws.close(code=4000)
        except (Refused, ValueError, TypeError):
            await ws.close(code=4001)
        return ws, None

    async def agent(self, request):
        """OBS 控制頁：它回報 OBS 的樣子，這裡下指令。"""
        ws, key = await self._enter(request, 'agent')
        if not key:
            return ws
        uid, obs = key['uid'], Obs(key['name'], ws.send_json, self.store.setting(key['uid'], 'scenes', {}))
        self.engine.attach(uid, obs)
        old, self._agents[uid] = self._agents.get(uid), ws
        if old and not old.closed:
            await old.close(code=4002)
        try:
            await ws.send_json({'t': 'hello', 'now': clock(), 'build': self._build, 'lang': self.store.setting(uid, 'lang', 'tw'), 'names': obs.words, 'auto': AUTO})
            told = obs.words
            while await self._still(ws, key):
                try:
                    m = await ws.receive(timeout=CHECK)
                except TimeoutError:
                    continue
                if m.type != WSMsgType.TEXT:
                    break
                try:
                    said = m.json()
                except ValueError:
                    continue
                if isinstance(said, dict) and self._agents.get(uid) is ws:
                    if said.get('t') != 'busy':   # OBS 忙到沒有回答那一頁：當作沒有變。一直這樣的話，15 秒後會說看不到 OBS
                        obs.heard(said)
                    # 控制頁靠這個知道連線還活著。alone：連不到中繼站時，可不可以自己切到「馬上回來」。
                    # OBS 的畫面會送回中繼站的話不可以：網站連不到，影像可能還是通的，切了反而讓觀眾看不到。這一場用不到中繼站的話也不可以
                    new = {} if obs.words == told else {'names': obs.words}       # 使用者改了哪個場景做什麼用，或換了場景群組
                    told, ch = obs.words, self.engine.channel(uid)
                    await ws.send_json({'t': 'ok', 'alone': ch['mode'] == 'obs' and not apart(self.engine.live(ch), obs), **new})
        except (ConnectionError, Refused):
            pass
        finally:
            obs.cut = True
            if self._agents.get(uid) is ws:
                del self._agents[uid]
        return ws

    async def screen(self, request):
        """浮層：有變才送，每秒最多一次。"""
        ws, key = await self._enter(request, 'overlay')
        if not key:
            return ws
        mine = self._overlays.setdefault(key['uid'], set())
        if len(mine) >= 10:
            await ws.close(code=4003)
            return ws
        mine.add(ws)
        last, sent = None, 0.0
        try:
            while await self._still(ws, key):
                picture = self.overlay.picture(key['uid'])
                if picture != last or mono() - sent >= BEAT:
                    await ws.send_json({**picture, 'now': clock(), 'build': self._build})
                    last, sent = picture, mono()
                try:
                    if (await ws.receive(timeout=TICK)).type != WSMsgType.TEXT:
                        break
                except TimeoutError:
                    pass
        except (ConnectionError, Refused):
            pass
        finally:
            mine.discard(ws)
        return ws

    async def _still(self, ws, key):
        if ws.closed:
            return False
        if self.accounts.valid(key['name']):
            return True
        await ws.close(code=4001)
        return False

    async def look(self, request):
        """WebSocket 連不上時，浮層改成每 5 秒來問一次。"""
        self._same_origin(request)
        try:
            d = await request.json()
        except ValueError:
            d = None
        key = self.accounts.by_key('overlay', d.get('code', '') if isinstance(d, dict) else '')
        return web.json_response({**self.overlay.picture(key['uid']), 'now': clock(), 'build': self._build}, headers={'Cache-Control': 'no-store'})

    async def locate(self, request):
        """OwnTracks 用 HTTP 模式送過來。只能寫，不能讀；停止分享或人在中國大陸時，收到就丟掉。"""
        try:
            name, _, secret = base64.b64decode(request.headers.get('Authorization', '').removeprefix('Basic ')).decode().partition(':')
        except ValueError:
            raise Refused('key', 401) from None
        key = self.accounts.by_key('loc', secret)
        if key['name'] != name:
            raise Refused('key', 401)
        try:
            p = await request.json()
        except ValueError:
            p = None
        uid = key['uid']
        if isinstance(p, dict) and self.store.setting(uid, 'share', True) and not self.store.setting(uid, 'china', False):
            self.places.feed(uid, p)
        return web.json_response([], headers={'Cache-Control': 'no-store'})

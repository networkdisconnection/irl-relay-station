"""Twitch 聊天室：匿名讀取，只能看不能說。有些地方連不上 Twitch，所以由這裡讀了再給儀表板。

只在有人在看、正在播，或是手機連著而且打開了聊天室指令的時候才連。不存檔，只在記憶體留最近 100 則。
有人訂閱、贈送訂閱、送小奇點或揪團時，也交給浮層。追隨不在聊天室裡，由 twitch.py 去問，再從 followed() 進來。
"""
import asyncio
import logging
import random
import re
import time
from collections import deque

import aiohttp

from .errors import Refused
from .loop import where
from .store import now

log = logging.getLogger('chat')
NAME = re.compile(r'[A-Za-z0-9_]{3,25}')
ORDERS = {'!start': 'start', '!brb': 'away', '!back': 'back', '!f': 'rewire', '!fix': 'rewire', '!stop': 'stop'}       # 整則留言只有這個字才算
LINE = re.compile(r'(?:@(\S+) )?(?::(\S+) )?([A-Z0-9]+)(?: #\S+)?(?: :(.*))?')


def parse(line):
    """IRC 的一行。回傳 (指令, 誰, 內容, 標籤)。"""
    m = LINE.match(line)
    if not m:
        return '', '', '', {}
    tags, source, what, text = m.groups()
    tags = dict(t.partition('=')[::2] for t in (tags or '').split(';'))
    who = plain(tags.get('display-name')) or tags.get('login') or (source or '').split('!')[0]
    text = (text or '').removeprefix('\x01ACTION ')
    return what, who[:40], ''.join(c for c in text if c.isprintable())[:500], tags


def plain(text):
    return (text or '').replace('\\s', ' ')[:40]


def boss(tags):
    """頻道主，或這個頻道的管理員。標籤是 Twitch 加上去的，留言的人改不了。一起開聊天室時，從別的頻道傳過來的不算。"""
    room = tags.get('room-id')
    return bool(room) and tags.get('source-room-id', room) == room and (tags.get('user-id') == room or tags.get('mod') == '1')


def event(tags):
    """訂閱、贈送訂閱、小奇點、揪團。其他的是 None。標籤的樣子看過真的聊天室。"""
    def n(k):
        v = tags.get(k, '')
        return int(v) if re.fullmatch(r'\d{1,8}', v) else 0

    if tags.get('source-room-id', tags.get('room-id')) != tags.get('room-id'):
        return None                      # 一起開聊天室時，別的頻道的
    kind = tags.get('msg-id')
    if n('bits'):
        return {'kind': 'bits', 'n': n('bits')}
    if kind in ('sub', 'resub', 'giftpaidupgrade', 'anongiftpaidupgrade', 'primepaidupgrade'):
        return {'kind': 'sub', 'n': n('msg-param-cumulative-months')}
    if kind == 'submysterygift':
        return {'kind': 'gift', 'n': n('msg-param-mass-gift-count')}
    if kind == 'subgift' and not tags.get('msg-param-community-gift-id'):       # 有這個編號的，上面那一則已經說過了
        return {'kind': 'gift', 'n': 1, 'to': plain(tags.get('msg-param-recipient-display-name'))}
    if kind == 'raid':
        return {'kind': 'raid', 'n': n('msg-param-viewerCount')}
    return None


class Room:
    def __init__(self, name):
        self.name, self.lines, self.task, self.idle = name, deque(maxlen=100), None, 0


class Chat:
    IDLE = 600                       # 沒人看、也沒在播，這麼久之後就離開
    SHOW = 8                         # 一則通知在畫面上幾秒
    BUSY = 60                        # 排隊排到這麼久以後，就不再排了
    FEW = 20                         # 追隨的只排到這裡：機器人一次來幾百個追隨時，訂閱和小奇點才不會被擠掉

    def __init__(self, conf, engine):
        self.conf, self.engine, self._rooms, self._http, self._shown = conf, engine, {}, None, {}

    async def close(self):
        for uid in list(self._rooms):
            self.leave(uid)
        if self._http:
            await self._http.close()

    def lines(self, uid):
        room = self._rooms.get(uid)
        return list(room.lines) if room else []

    def followed(self, uid, who):
        """有人追隨。"""
        self._say(uid, {'at': now(), 'who': who, 'text': '', 'kind': 'follow', 'n': 0})
        self.show(uid, {'kind': 'follow', 'who': who}, self.FEW)

    def _say(self, uid, said):
        room = self._rooms.get(uid)
        if room:
            room.lines.append(said)
        self.engine.send(uid, {'t': 'chat', 'lines': [said]})

    def show(self, uid, one, most=BUSY):
        """排進畫面上的通知，一次一則。"""
        t, queue = time.time(), self._shown.setdefault(uid, deque(maxlen=20))
        start = max(t, queue[-1]['until'] + .5 if queue else 0)
        if start - t < most:
            queue.append({**one, 'from': start, 'until': start + self.SHOW})

    def showing(self, uid):
        """現在要出現在畫面上的那一則。沒有就是 None。"""
        t = time.time()
        for one in self._shown.get(uid, ()):
            if one['from'] <= t < one['until']:
                return {**{k: one.get(k, '') for k in ('kind', 'who', 'n', 'to')}, 'until': int(one['until'] * 1000)}
        return None

    def forget(self, uid):
        self.leave(uid)
        self._shown.pop(uid, None)

    def leave(self, uid):
        room = self._rooms.pop(uid, None)
        if room:
            room.task.cancel()

    def tick(self):
        """每 5 秒看一次誰需要聊天室。"""
        wanted = {}
        for ch in self.engine.channels():
            uid = ch['user_id']
            name = self.engine.store.setting(uid, 'twitch')
            ready = self.engine.live(ch).since is not None and self.engine.store.setting(uid, 'orders', False)       # 等著聽 !start
            if name and (self.engine.listeners.get(uid) or ch['air'] == 'on' or ready):
                wanted[uid] = name
        for uid, room in list(self._rooms.items()):
            room.idle = 0 if uid in wanted else room.idle + 5
            if room.idle >= self.IDLE or wanted.get(uid, room.name) != room.name:
                self.leave(uid)
        for uid, name in wanted.items():
            if uid not in self._rooms:
                room = self._rooms[uid] = Room(name)
                room.task = asyncio.ensure_future(self._stay(uid, room))

    async def _stay(self, uid, room):
        """斷了就重連，越久越慢。"""
        wait = 5
        while True:
            try:
                if self._http is None:
                    self._http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, connect=10))
                async with self._http.ws_connect(self.conf.chat_url, heartbeat=60, max_msg_size=64 * 1024) as ws:
                    await ws.send_str('CAP REQ :twitch.tv/tags twitch.tv/commands')
                    await ws.send_str(f'NICK justinfan{random.randint(10000, 99999)}')
                    await ws.send_str(f'JOIN #{room.name.lower()}')
                    async for m in ws:
                        if m.type != aiohttp.WSMsgType.TEXT:
                            break
                        wait = 5
                        for line in m.data.split('\r\n'):
                            await self._heard(uid, room, ws, line)
            except Exception as e:                # 不管出什麼錯都要再連，不然聊天室會一直空著
                log.info('聊天室斷線：%s', where(e))
            await asyncio.sleep(wait)
            wait = min(wait * 2, 60)

    async def _heard(self, uid, room, ws, line):
        what, who, text, tags = parse(line)
        if what == 'PING':
            return await ws.send_str('PONG :' + text)
        more = event(tags) if what in ('PRIVMSG', 'USERNOTICE') else None
        if more:
            more['who'] = '' if tags.get('login') == 'ananonymousgifter' else who       # 匿名送的，由畫面決定怎麼稱呼
            self.show(uid, more)
        if more or (what == 'PRIVMSG' and text):
            self._say(uid, {'at': now(), 'who': who, 'text': text, **(more or {})})
        word = text.strip().lower().replace('！', '!')         # 中文輸入法打出來的是全形
        if what == 'PRIVMSG' and word in ORDERS and boss(tags) and self.engine.store.setting(uid, 'orders', False):
            self.engine.spawn(self._obey(uid, word))

    async def _obey(self, uid, word):
        """聊天室裡不能回話，所以做不到的時候寫在時間軸。"""
        try:
            await self.engine.do(uid, ORDERS[word], by='chat')
        except Refused as e:
            self.engine.note(uid, 'order', word=word, why=e.code)

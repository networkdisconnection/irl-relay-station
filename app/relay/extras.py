"""可選功能的零件：定位、天氣、浮層、聊天室、追隨通知，和不用登入的進出口。"""
import asyncio

from .chat import Chat
from .devices import Devices
from .loop import every
from .overlay import Overlay
from .place import Places
from .twitch import Twitch
from .weather import Weather


class Extras:
    def __init__(self, conf, store, vault, accounts, engine):
        self.places, self.weather, self.chat = Places(store, vault), Weather(conf), Chat(conf, engine)
        self.twitch = Twitch(conf, store, vault, engine, self.chat)
        self.overlay = Overlay(store, engine, self.places, self.weather, self.chat)
        self.devices = Devices(store, accounts, engine, self.overlay, self.places)
        engine.on_start.append(self.places.began)

    async def run(self):
        async with asyncio.TaskGroup() as g:
            g.create_task(every(5, self.chat.tick))
            g.create_task(every(5, self.twitch.tick))
            g.create_task(every(3600, self.twitch.renew))
            g.create_task(every(60, self.places.trim))

    def forget(self, uid):
        """帳號停用或刪除：手邊的位置、聊天室和 Twitch 的連線馬上丟掉。"""
        self.places.forget(uid)
        self.chat.forget(uid)
        self.twitch.forget(uid)

    async def close(self):
        await self.chat.close()
        await self.twitch.close()
        await self.weather.close()

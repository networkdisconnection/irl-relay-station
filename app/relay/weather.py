"""天氣和城市名。所有人共用快取：同一格（約 11 公里）10 分鐘內只查一次，連不上時 2 分鐘後再試。

天氣來自 Open-Meteo（CC BY 4.0），城市名來自 OpenStreetMap 的 Nominatim（ODbL）。送出去的座標都先取過整數位。
"""
import asyncio
import logging
import time

import aiohttp

from .loop import where

log = logging.getLogger('weather')
mono = time.monotonic
AGENT = {'User-Agent': 'irl-relay/1.0 (private stream overlay)'}


class Weather:
    FRESH, RETRY = 600, 120
    GAP = 15                         # Nominatim：定時查詢一分鐘最多 4 次

    def __init__(self, conf):
        self.conf, self._http = conf, None
        self._cells, self._names, self._busy, self._asked, self._tasks = {}, {}, {}, -1e9, set()

    async def close(self):
        if self._http:
            await self._http.close()

    async def _get(self, url, **query):
        if self._http is None:
            self._http = aiohttp.ClientSession(headers=AGENT, timeout=aiohttp.ClientTimeout(total=8))
        async with self._http.get(url, params=query) as r:
            r.raise_for_status()
            return await r.json(content_type=None)

    def _later(self, key, work, *args):
        """在背景查，同一件事不重複查。"""
        if self._busy.get(key, -1e9) > mono() - self.RETRY:
            return
        self._busy[key] = mono()

        async def run():
            try:
                await work(*args)
                self._busy.pop(key, None)
            except Exception as e:
                log.warning('查不到：%s', where(e))
        task = asyncio.ensure_future(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def at(self, lat, lon):
        """這一格的天氣：{temp, code, day}。還沒有、或舊到不能用，就是 None。"""
        cell = round(lat, 1), round(lon, 1)
        found, when = self._cells.get(cell, (None, -1e9))
        if mono() - when > self.FRESH:
            self._later(cell, self._ask, cell)
        return found if mono() - when < 3 * self.FRESH else None

    async def _ask(self, cell):
        d = await self._get(self.conf.weather_url, latitude=cell[0], longitude=cell[1], current='temperature_2m,weather_code,is_day')
        now = d['current']
        self._cells[cell] = {'temp': float(now['temperature_2m']), 'code': int(now['weather_code']), 'day': bool(now['is_day'])}, mono()
        while len(self._cells) > 200:
            self._cells.pop(next(iter(self._cells)))

    def city(self, lat, lon, lang):
        """城市名。0.1 度分不出台北和新北，所以用 0.01 度（約 1 公里），查過的記一天。"""
        spot = round(lat, 2), round(lon, 2), lang
        name, when = self._names.get(spot, (None, -1e9))
        if mono() - when > 86400 and mono() - self._asked > self.GAP:
            self._asked = mono()
            self._later(spot, self._name, spot)
        return name

    async def _name(self, spot):
        # zoom 12 才一定有城市名。10 的話，台北只會回「建成次分區」
        d = await self._get(self.conf.city_url, lat=spot[0], lon=spot[1], format='json', zoom=12,
                            **{'accept-language': 'zh-Hant,zh-TW,zh,en' if spot[2] == 'tw' else 'zh-Hans,zh-CN,zh,en'})
        a = d.get('address') or {}
        name = next((a[k] for k in ('city', 'town', 'municipality', 'county', 'state_district', 'state') if isinstance(a.get(k), str)), '')
        self._names[spot] = name[:40], mono()
        while len(self._names) > 500:
            self._names.pop(next(iter(self._names)))

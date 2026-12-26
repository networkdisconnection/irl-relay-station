"""手機定位（OwnTracks）。位置只放記憶體，最多 60 分鐘：不寫磁碟、不寫 log，管理者也看不到。

算法照現有的 gps 服務：里程用「錨點」算，站著不動時的飄移不會累積成距離。
"""
import json
import math
import random
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import features
from .store import now

KEEP = 3600                  # 位置最多留多久
STALE = 330                  # 站著不動時，OwnTracks 5 分鐘才送一次，所以要比 300 秒長
GOOD = 30.0                  # 精度比這差（公尺）的點，不算距離也不進軌跡
STEP, DOT = 5.0, 10.0        # 離錨點至少這麼遠才算移動；軌跡的點至少隔這麼遠
GAP, FASTEST = 300.0, 200.0  # 一次跳超過 300 公尺又隔很久，或算出來超過時速 200：不算距離

RINGS = [[(x / 100, y / 100) for x, y in r] for r in json.loads((Path(__file__).parent / 'mainland.json').read_text())]
EDGE = .2                    # 輪廓不夠細，外面約 20 公里內也當作在裡面（珠江口、近海的島）。寧可多丟
# 離大陸太近的地方直接寫範圍，先看這裡：香港、澳門、金門、馬祖
NEAR = [
    [(113.80, 22.10), (113.80, 22.37), (113.90, 22.44), (113.945, 22.472), (114.005, 22.498), (114.03, 22.504), (114.055, 22.5135),
     (114.08, 22.516), (114.095, 22.524), (114.113, 22.5325), (114.129, 22.538), (114.145, 22.546), (114.154, 22.555), (114.168, 22.561),
     (114.18, 22.556), (114.222, 22.5475), (114.26, 22.545), (114.32, 22.565), (114.50, 22.50), (114.50, 22.10)],
    [(113.545, 22.10), (113.545, 22.15), (113.528, 22.19), (113.533, 22.212), (113.54, 22.2165), (113.56, 22.214), (113.61, 22.21), (113.61, 22.10)],
    [(118.18, 24.36), (118.18, 24.53), (118.50, 24.53), (118.50, 24.36)],
    [(119.88, 25.93), (119.88, 26.28), (120.06, 26.28), (120.06, 25.93)], [(120.45, 26.33), (120.45, 26.40), (120.52, 26.40), (120.52, 26.33)]]


def _inside(ring, x, y):
    hit = False
    for (ax, ay), (bx, by) in zip(ring, ring[1:] + ring[:1]):
        if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
            hit = not hit
    return hit


def _edge(ring, x, y):
    """離這一圈的邊有多遠，單位是度。"""
    best = 9.0
    for (ax, ay), (bx, by) in zip(ring, ring[1:] + ring[:1]):
        dx, dy = bx - ax, by - ay
        along = max(0, min(1, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy or 1)))
        best = min(best, math.hypot(x - ax - along * dx, y - ay - along * dy))
    return best


def mainland(lat, lon):
    """在不在中國大陸。在那裡做未經許可的測繪是違法的，所以落在裡面的點直接丟掉。"""
    if not (17 < lat < 54.5 and 73 < lon < 135.5) or any(_inside(r, lon, lat) for r in NEAR):
        return False
    return any(_inside(r, lon, lat) for r in RINGS) or any(_edge(r, lon, lat) < EDGE for r in RINGS)


def meters(a, b):
    r = math.pi / 180
    s = math.sin((b[0] - a[0]) * r / 2) ** 2 + math.cos(a[0] * r) * math.cos(b[0] * r) * math.sin((b[1] - a[1]) * r / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(s))


def bearing(a, b):
    r = math.pi / 180
    y = math.sin((b[1] - a[1]) * r) * math.cos(b[0] * r)
    x = math.cos(a[0] * r) * math.sin(b[0] * r) - math.sin(a[0] * r) * math.cos(b[0] * r) * math.cos((b[1] - a[1]) * r)
    return round(math.degrees(math.atan2(y, x)) + 360) % 360


def number(v, low, high):
    """使用者的手機送來的值：不是數字，或超出範圍，就當作沒有。"""
    ok = isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and low <= v <= high
    return float(v) if ok else None


class Place:
    """一位使用者的位置，和算出來的速度、里程。"""

    def __init__(self):
        self.day, self.day_m, self.live_m = '', 0.0, 0.0
        self.clear()

    def clear(self):
        self.points, self.last = deque(), None               # (時間, 緯度, 經度)
        self.kmh, self._anchor, self.china = None, None, False

    def trim(self, t):
        while self.points and self.points[0][0] < t - KEEP:
            self.points.popleft()
        if self.last and self.last[0] < t - KEEP:
            self.last = self._anchor = self.kmh = None

    def feed(self, p, hours=8):
        """收一筆 OwnTracks 的定位。回傳有沒有用上。"""
        t = now()
        self.trim(t)
        lat, lon = number(p.get('lat'), -90, 90), number(p.get('lon'), -180, 180)
        if p.get('_type') != 'location' or lat is None or lon is None:
            return False
        if mainland(lat, lon):
            self.clear()
            self.china = True
            return False
        acc, at = number(p.get('acc'), 0, 1e5), number(p.get('tst'), 0, 4e9)
        at = int(at) if at and at < t + 600 else t           # 手機的時間不可信時，用收到的時間
        if at < t - KEEP or (self.last and at <= self.last[0]):
            return False                                     # 手機連不上時排隊的舊資料，晚到的一律不要
        self.china, here = False, (at, lat, lon)
        day = f'{datetime.fromtimestamp(at, timezone(timedelta(hours=hours))):%Y-%m-%d}'
        if day != self.day:
            self.day, self.day_m = day, 0.0
        if acc is not None and acc <= GOOD:
            self._walk(here, acc)
            if not self.points or meters(self.points[-1][1:], here[1:]) >= DOT:
                self.points.append(here)
        self.last = here
        return True

    def _walk(self, here, acc):
        if self._anchor is None:
            self._anchor = here
            return
        far, secs = meters(self._anchor[1:], here[1:]), here[0] - self._anchor[0]
        kmh = far / secs * 3.6 if secs > 0 else math.inf
        if far >= max(STEP, 2 * acc):                        # 真的有移動
            fine = kmh <= FASTEST and (far <= GAP or secs <= 60)
            if fine:
                self.day_m, self.live_m = self.day_m + far, self.live_m + far
            self.kmh, self._anchor = kmh if fine and secs <= 900 else None, here
        elif secs >= 30:
            self.kmh = kmh if secs <= 900 else 0.0

    def speed(self, reset):
        """速度和里程。太久沒更新就不給，不留一個凍住的數字。"""
        if not self.last or now() - self.last[0] > STALE:
            return None
        return {'kmh': round(self.kmh or 0, 1), 'km': round((self.live_m if reset == 'live' else self.day_m) / 1000, 2)}

    def map(self, minutes, radius, home):
        """地圖用的：先延遲，再拿掉隱私區裡的點，並在那裡斷開，不會畫出一條穿過去的直線。"""
        seen = [p for p in self.points if p[0] <= now() - minutes * 60]
        hidden = [bool(home and radius) and meters(home, p[1:]) <= radius for p in seen]
        if not seen or hidden[-1]:
            return None
        track, part = [], []
        for p, hide in zip(seen, hidden):
            if hide:
                track, part = track + [part], []
            else:
                part.append([round(p[2], 5), round(p[1], 5)])
        way = seen[-2:]
        return {'lat': round(seen[-1][1], 5), 'lon': round(seen[-1][2], 5), 'track': [s for s in track + [part] if len(s) > 1],
                'to': bearing(way[0][1:], way[1][1:]) if len(way) > 1 else None}


class Places:
    """所有人的位置。隱私區的圓心用主金鑰加密後才存，不然一重開就忘了要藏哪裡。"""

    def __init__(self, store, vault):
        self.store, self.vault, self._by = store, vault, {}

    def of(self, uid):
        return self._by.setdefault(uid, Place())

    def forget(self, uid):
        self._by.pop(uid, None)

    def began(self, uid):
        """新的一場：這一場的里程歸零。"""
        self.of(uid).live_m = 0.0

    def trim(self):
        for place in self._by.values():
            place.trim(now())

    def feed(self, uid, p):
        place, zone = self.of(uid), features.load(self.store.user(uid))['clock']['opt']['zone']
        if place.feed(p, features.ZONES[zone]) and not self.home(uid):
            self.mark(uid)                                   # 第一次分享的地方，當成第一個隱私區

    def home(self, uid):
        sealed = self.store.setting(uid, 'home')
        if not sealed:
            return None
        lat, lon = self.vault.open(sealed, f'{uid}:home').split(',')
        return float(lat), float(lon)

    def mark(self, uid):
        """把現在的位置設成隱私區。圓心故意偏 100 到 200 公尺：不然從軌跡斷掉的地方就能反推出來。"""
        last = self.of(uid).last
        if not last:
            return False
        way, far = random.uniform(0, 2 * math.pi), random.uniform(100, 200) / 111320
        lat, lon = last[1] + far * math.cos(way), last[2] + far * math.sin(way) / max(.1, math.cos(math.radians(last[1])))
        self.store.keep(uid, 'home', self.vault.seal(f'{lat:.5f},{lon:.5f}', f'{uid}:home'))
        return True

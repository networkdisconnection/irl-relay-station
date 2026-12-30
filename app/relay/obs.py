"""OBS 控制頁：使用者的 OBS 裡開著一頁我們的網頁（/agent），它往外連到這裡，收到指令就切場景、開播、下播。

不開 obs-websocket，使用者的電腦不用裝程式。一個頻道同時只接受一個控制頁。
"""
import asyncio
import time

from .errors import Refused

mono = time.monotonic

ALIVE = 15           # 這麼久沒消息，就說看不到 OBS（控制頁每 5 秒報一次）
WAIT = 5             # 指令的期限
SWITCH, FULL = 4, 5  # OBS 給這一頁的權限：4 可以切場景，5 還可以開播和下播
# 場景範本裡的名稱，繁體和簡體都認得。使用者也可以自己指定場景，名稱不用一樣
ROLES = {
    'open': ('開場', '开场'), 'live': ('實況', '直播'), 'low': ('低碼率', '低码率'),
    'brb': ('馬上回來', '马上回来'), 'away': ('暫離', '暂离'), 'end': ('收播',)}
AUTO = ('live', 'low', 'brb')      # 只在這三個之間自動切。人在開場、暫離、收播時，絕對不動
# OBS 為什麼沒在串流：有人在電腦上按了停止、正在開始、中繼站叫它停的、它自己停的。
# 斷線之後，它有時候不重連，直接就停了（docs/decisions.md）。直播中遇到後面兩種，要叫它重新開始
DOWN = 'told', 'broke'
ENDS = 'asked', 'start', *DOWN
HELD = 30                          # 串流撐了這麼久，才算真的接上過


class Obs:
    """一個連上來的控制頁。"""

    def __init__(self, key, send, mine=None):
        self.key, self._send, self._n = key, send, 0
        self.mine, self.all, self.at = mine or {}, [], ''       # 自己指定的 {用途: 場景}、OBS 裡有哪些場景、現在在哪一個
        self.level, self.streaming, self.seen = 0, False, mono()
        self._sort()
        self.known = False                        # 回報過了沒有。還沒有的時候，不能當作 OBS 沒在播
        self.reports = 0                          # 這條連線回報過幾次
        self.end = ''                             # 為什麼沒在串流（ENDS）。控制頁沒看到就是空的，例如 OBS 當掉又打開
        self.tried, self.wait = 0, 0              # 上一次叫它重新開始的時間、隔幾秒才能再叫
        self.on_at = mono()                       # 從什麼時候開始串流
        self.missed = False                       # 直播中不見了，時間軸上已經記過
        self.cut = False                          # 連線斷了。多半馬上就會連回來，所以還不說看不到 OBS，但不再對它下指令

    def heard(self, m):
        """控制頁回報 OBS 現在的樣子。內容來自使用者的電腦，所以只挑認得的。"""
        self.all = [n for n in m['scenes'] if n and isinstance(n, str)][:200] if isinstance(m.get('scenes'), list) else []
        self.at = m['scene'] if isinstance(m.get('scene'), str) else ''
        self._sort()
        self.level = m['level'] if m.get('level') in range(6) else 0
        was, on = self.streaming, m.get('streaming') is True
        if on != was:
            if was and mono() - self.on_at > HELD:
                self.wait = 0                     # 好好地播了一陣子才停的：馬上就可以叫它重新開始，之後要等多久也從頭算
            self.on_at = mono()
        self.end = m['end'] if not on and m.get('end') in ENDS else ''
        self.streaming, self.seen, self.known, self.reports = on, mono(), True, self.reports + 1

    def choose(self, mine):
        """使用者在網站上改了哪個場景做什麼用。"""
        self.mine = mine
        self._sort()

    def _sort(self):
        """每種用途是哪個場景。自己指定的優先，其他的照名稱找；一個場景只算一種。

        指定的場景不在的話也照名稱找：換了場景群組，範本和自己的場景都還是能用。
        words：控制頁認場景用的，也用來說缺了哪些。names：用途對到的場景。scene：現在的場景是哪種用途。
        own：「實況」是使用者自己的場景，裡面不一定有手機的畫面。
        """
        have = set(self.all)
        self.own = self.mine.get('live') in have
        taken, self.words = have & set(self.mine.values()), {}
        for role, known in ROLES.items():
            own, by_name = self.mine.get(role), [n for n in known if n not in taken]
            if own in have:
                self.words[role] = [own]
            elif own != '' and have & set(by_name):
                self.words[role] = by_name
            elif own:
                self.words[role] = [own]          # 改過名稱，或刪掉了：控制頁會說找不到
            else:
                self.words[role] = [] if self.mine else by_name      # 自己指定過的人，沒選的就是不用
        self.names = {role: next(n for n in self.all if n in words) for role, words in self.words.items() if have & set(words)}
        self.scene = next((role for role, words in self.words.items() if self.at in words), '')

    def follow(self, old):
        """同一台電腦斷線又連回來：第一次回報之前，先當作跟剛剛一樣。隔太久的話就等它回報：這段時間裡，人可能已經停掉 OBS 了。"""
        self.level, self.all, self.at, self.streaming, self.known, self.on_at = old.level, old.all, old.at, old.streaming, old.known and old.alive, old.on_at
        self._sort()
        self.end, self.tried, self.wait = old.end, old.tried, old.wait

    @property
    def alive(self):
        return mono() - self.seen < ALIVE

    async def order(self, what, role=''):
        """下一個指令，等 OBS 回報真的變了才算數。指令有期限，晚到的控制頁會自己丟掉。"""
        if not self.alive or self.cut:
            raise Refused('noobs', 409)
        if self.level < (SWITCH if role else FULL):
            raise Refused('obslevel', 409)
        if role and role not in self.names:
            raise Refused('noscene', 409)
        self._n, before = self._n + 1, self.reports
        try:
            await self._send({'t': 'do', 'id': self._n, 'what': what, 'scene': self.names.get(role), 'until': int((time.time() + WAIT) * 1000)})
        except ConnectionError:
            self.cut = True
            raise Refused('noobs', 409) from None
        until = time.monotonic() + WAIT
        while self.scene != role if role else self.streaming != (what == 'start'):
            if self.cut or time.monotonic() > until:
                # 有回報，只是沒有開始：多半是 OBS 的串流設定不對，電腦上會跳出錯誤訊息
                raise Refused('nostart' if what == 'start' and self.reports > before else 'noobs', 409)
            await asyncio.sleep(.05)


def wanted(live, scene, t):
    """觀眾該看到哪個場景。None＝還不確定，先不動。

    手機連回來之後，OBS 最多要 5 秒才會再試一次，接上之後還要幾秒才有畫面。太早切會看到黑畫面，所以也要看 OBS 拉到了沒有。
    """
    ready = live.in_obs(t)
    if ready is False:
        return 'brb'
    if scene == 'brb' and (ready is None or live.flow is None or t - live.flow < 5):
        return None
    if live.weak:
        return 'low'
    if scene == 'brb':                            # 速度在 800 到 1000 之間，不算弱也不算恢復的話，也先讓觀眾看得到畫面
        return 'low' if live.steady is None else 'live'
    return 'live' if live.steady is not None and t - live.steady >= 5 else None

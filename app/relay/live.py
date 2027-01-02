"""一個頻道的直播規則：現在算不算斷線、該不該開播或下播、OBS 該換到哪個場景、格式對不對。

這裡只看手邊的數字，不碰資料庫和網路，所以可以單獨測（tests/unit/test_live.py）。真的去做的是 engine.py。
"""
import asyncio
from collections import deque

from .obs import AUTO, DOWN, FULL, SWITCH, wanted
from .store import now

WEAK, FINE = 800, 1000       # kbps。低於 800 持續 3 秒算訊號弱；1000 以上持續 5 秒才算恢復
LATE, PROMPT = 5 / 6, 1 / 2  # 來回時間是延遲目標的幾成。太久也算訊號弱：缺的封包來不及重送，速度看起來夠，畫面還是會破
HELD = 1000, 3000            # 毫秒。延遲目標（手機的 latency）最多算這麼多，最少也算這麼多。懶人包建議 3 秒，也可以選 2 秒或 1 秒
START = 3                    # 連續收到 3 秒才開播
SILENT = 4                   # 這麼久沒資料，畫面上就說手機斷線
READY = 5                    # OBS 接上之後，最多要這麼久才有畫面：等下一個關鍵格 2 秒，認格式、解碼再 2 秒多
STOPPED = 3                  # 連線不見時，離最後一次有資料不到 3 秒，就是按了停止
HOLD_END = 600
TOO_FAST, TOO_LONG = 10_000, 60
QUEUED, PATIENT, AGAIN = 10_000, 3, 10      # 封包要走 10 秒以上才到，而且持續 3 秒：網路在排隊，只有重新連線才會回到現在。10 秒後還是這樣就再說一次
LINE = 2250                  # kbps。線路檢測至少要這麼快：訊號差時請使用者把位元率調到 2,500，實際會少一點
LAG = 2                      # 電腦連不上 Twitch 的走法，OBS 拉畫面的緩衝是 2 秒，所以要多等這麼久才有畫面
ARRIVE = 15                  # 叫 OBS 開始送之後，最多等這麼久
BACK = {1: 'obs', 2: 'via'}  # channels.solo：這一場先只用手機播，下播之後回到哪一種
LATELY, ONCE = 600, 20       # 秒。「最近斷線幾次」看多久以前的；隔不到這麼久的，算同一次
REWIRE = 30                  # 秒。聊天室的 !f 隔這麼久才能再做一次。連著做的話，觀眾會一直看到「馬上回來」
HUMAN = 'me', 'chat'         # 人說要做的：在網頁上按，或是在聊天室下指令
TRIED = {'relay': 1, 'obs': 1, 'via': 2}      # channels.tried：手機的畫面和 OBS 送回來的，分開試播
TWITCH = {'H264'}            # Twitch 收的影像格式


class Live:
    """一個頻道在記憶體裡的狀態。每秒 feed() 一次。"""

    def __init__(self, uid, code, t):
        self.uid, self.code, self.lock = uid, code, asyncio.Lock()
        self.id = self.conn = None                # 手機現在那條連線
        self.since = None                         # 這次推流從什麼時候開始；None＝沒有手機
        self.used = False                         # 手機這一場連上過沒有
        self.fresh = t                            # 最後一次收到新資料
        self.boot, self.gone, self.how = t, t, 'lost'         # 程式剛啟動時，不知道手機是怎麼不見的，當作斷訊
        self.total, self._t = None, t             # None＝程式剛啟動，手機先前傳的已經算過了
        self.rates = deque(maxlen=5)              # 每秒的 kbps
        self.points = deque(maxlen=120)           # 5 秒一點，10 分鐘
        self.loss, self.lost = None, 0            # 補回前的掉包，百分比；這次推流沒補回來的封包
        self._packets = deque(maxlen=4)           # 每秒看到的 Conn.packets，最舊的是 3 秒前
        self._counted, self._trouble = 0, -1e9    # 這條連線看過的缺口；線路上次出狀況是什麼時候
        self.rx = self.tx = 0                     # 還沒存進資料庫的流量
        self.fast_since = None
        self.cut = None                           # 畫面太晚，中繼站自己踢掉的是哪一條連線。由踢的人記
        self.tracks = None                        # {'H264': (1920, 1080), 'MPEG-4 Audio': None}
        self.good_at = None                       # 最後一次確認畫面和聲音的格式都對
        self.forward, self.forward_since, self._sent = None, t, None
        self.readers, self._read = [], None       # 使用者的 OBS
        self.pulled, self.pulled_at = False, t    # OBS 有沒有在拉這支手機的畫面，從什麼時候開始是這樣
        self.lag = 0                              # OBS 拉畫面的緩衝比平常多幾秒
        self.prog = None                          # OBS 送回來的畫面，也用一個 Live 來看
        self.missed = False                       # 直播中 OBS 的畫面不見了，時間軸上已經記過
        self.drops = deque(maxlen=99)             # 這一場直播裡，電腦那一段斷線的時間
        self.unsure = False                       # OBS 剛剛沒有在拉畫面了，還不知道算不算斷線
        self.rewired = -1e9                       # 上次是什麼時候叫 OBS 重新連接畫面
        self.writer = ''                          # 現在是誰在寫 out：w-＝手機的畫面，b-＝OBS 的畫面
        self.block = None                         # 為什麼不能開播
        self._clear()

    def _clear(self):
        self.rates.clear()
        self.weak = self.frozen = self._rough = False
        self._bad = self._ok = self._still = self._piled = None
        self.steady = self.flow = None            # 從什麼時候開始夠快；從什麼時候開始一直有資料
        self.usual, self._lost_at = 0.0, -1e9

    def feed(self, conn, t):
        """每秒一次。conn 是手機那條連線，沒有就是 None。回傳這一秒發生的事。"""
        did = []
        if conn is None:
            if self.since is not None:
                cut = self.cut == self.id         # 不是人按了停止。時間軸上已經寫了畫面晚了幾秒，不用再說一次斷線
                self.how = 'stop' if t - self.fresh < STOPPED and not cut else 'lost'
                self.since, self.gone, self.id, self.conn, self.tracks, self.fast_since = None, t, None, None, None, None
                self._clear()
                did += [] if cut else [self.how]
            self.total = 0
            return did
        if self.since is None:
            self.since, self.gone, self.lost, self.used = t, None, 0, True
            did.append('on')
        if conn.id != self.id:                    # 換了一條連線，數字從頭算
            first = self.total is None
            self.id, self.total, self.fresh, self._counted = conn.id, conn.rx if first else 0, t, 0
            self.rates.clear()
            self._packets.clear()
            self.loss = self.tracks = None
        got, passed = conn.rx - self.total, max(t - self._t, .001)
        if got > 0:
            if self.flow is None or t - self.fresh >= SILENT:
                self.flow = t
            self.fresh = t
        if self.total:                            # 第一次看到時，不知道這些資料花了多久
            self.rates.append(got * 8 / 1000 / passed)
        self.rx += got
        if conn.packets:
            self._count(conn.packets, got == 0 or (conn.rtt or 0) > 400, t)
        self.total, self._t, self.conn = conn.rx, t, conn
        return did + self._judge(t)

    def _count(self, packets, bad, t):
        """掉包和沒補回來的封包，由三個累計算出來。"""
        self._packets.append(packets)
        (gaps, before, start), (_, filled, got) = self._packets[0], packets
        self.loss = max(0, 100 * (filled - before) / (got - start)) if got > start else self.loss or 0.0
        if bad or self.loss >= 10:
            self._trouble = t
        # 剛缺的還在等重送，不算。3 秒前（手機的緩衝）就缺的，扣掉到現在補上的，剩下的就是沒補回來的
        new = gaps - filled - self._counted
        if new > 0 and len(self._packets) == 4:
            self._counted += new
            # 有的網路會把封包的順序弄亂：缺的那個晚一點自己就到了。所以線路真的出過狀況，才算沒補回來
            if t - self._trouble < 10:
                self.lost, self._lost_at = self.lost + new, t

    @property
    def kbps(self):
        last = list(self.rates)[-3:]
        return sum(last) / len(last) if last else 0

    def _judge(self, t):
        did, avg, rtt = [], self.kbps, self.conn.rtt or 0
        held = min(max(self.conn.wait or HELD[1], HELD[0]), HELD[1])
        if len(self.rates) < 3:
            return did
        good, poor = avg >= FINE and rtt < PROMPT * held, avg < WEAK or rtt >= LATE * held
        self.steady = (t if self.steady is None else self.steady) if good else None
        if self.weak:
            self._ok = (t if self._ok is None else self._ok) if good else None
            if self._ok is not None and t - self._ok >= 5:
                self.weak, self._bad = False, None
                did.append('fine')
        else:
            self._bad = (t if self._bad is None else self._bad) if poor else None
            if self._bad is not None and t - self._bad >= 3:
                self.weak, self._ok = True, None
                did.append('weak')
        # 上傳突然掉到平常的 15% 以下，但線路正常：多半是相機斷了，或 App 被切到背景。
        # RTMPS 沒有延遲和掉包的數據，分不出來，所以只看 SRT
        calm = self.conn.kind == 'srt' and rtt < 200 and (self.loss or 0) < 3 and t - self._lost_at > 5
        if avg >= .5 * self.usual or not calm:    # 變慢的過程中線路有狀況：是 App 自己把速度降下來，不是相機停了
            self._rough = not calm
        if self.usual and 0 < avg < .15 * self.usual and calm and not self._rough:
            self._still = t if self._still is None else self._still
            if t - self._still >= 5 and not self.frozen:
                self.frozen = True
                did.append('frozen')
        else:
            self._still = None
            if self.frozen and avg >= .3 * self.usual:
                self.frozen = False
                did += [] if self.weak or 'fine' in did else ['fine']
        if avg >= FINE and not self.weak and not self.frozen:
            self.usual = avg if not self.usual else self.usual + (avg - self.usual) * .05
        # 網路變慢卻不丟掉封包的話，會一直排在手機那邊：畫面越來越晚，速度看起來還有一點，也不會自己斷線
        self._piled = (t if self._piled is None else self._piled) if rtt >= QUEUED else None
        if self._piled is not None and t - self._piled >= PATIENT:
            self._piled = t + AGAIN - PATIENT
            did.append('late')
        # 單路超過 10 Mbps 持續 60 秒就踢線
        self.fast_since = (t if self.fast_since is None else self.fast_since) if avg > TOO_FAST else None
        if self.fast_since is not None and t - self.fast_since >= TOO_LONG:
            self.fast_since = None
            did.append('toofast')
        return did

    def silent(self, t):
        return self.since is None or t - self.fresh >= SILENT

    def wrong(self, video=TWITCH):
        """格式哪裡不對：codec＝影像，mute＝沒有聲音。None＝都對，或還不知道是什麼格式。"""
        if not self.tracks:
            return None
        return 'codec' if not video & self.tracks.keys() else None if 'MPEG-4 Audio' in self.tracks else 'mute'

    def format_ok(self, video=TWITCH):
        return bool(self.tracks) and not self.wrong(video)

    def saw_forward(self, f, t):
        state, sent = f or (None, 0)
        if state == 'forwarding' and not sent and self.forward == 'error':
            state = 'error'                       # MediaMTX 正在重試。它一開始試就說 forwarding，要真的送出東西才算連上
        if state != self.forward:
            self.forward, self.forward_since = state, t
        if self._sent is not None:
            self.tx += sent - self._sent if sent >= self._sent else sent
        self._sent = sent

    def saw_readers(self, conns, t, shown=True):
        """OBS 拉手機畫面的連線。shown：OBS 在會放手機畫面的場景。有的人設定成離開那個場景就關掉來源，那不是斷線。"""
        seen = {c.id: c.tx for c in conns}
        if self._read is not None:
            self.tx += sum(max(0, n - self._read.get(i, 0)) for i, n in seen.items())
        self.readers, self._read = conns, seen
        if bool(conns) != self.pulled:
            self.pulled, self.pulled_at, self.unsure = bool(conns), t, not conns and t - self.rewired > 5       # 叫它重新連接的，不算斷線
        if self.unsure and t - self.pulled_at >= 2:       # 等 2 秒再看：如果是換了場景，控制頁這時候已經說了
            self.unsure = False
            if shown and not self.silent(t):      # 手機好好的，OBS 卻沒有在拉畫面
                self.dropped(t)

    def dropped(self, t):
        """電腦那一段斷線了。OBS 拉畫面和送畫面常常一起斷，只差幾秒，所以算同一次。"""
        if not self.drops or t - self.drops[-1] > ONCE:
            self.drops.append(t)

    def lately(self, t):
        """最近十分鐘，電腦那一段斷線幾次。"""
        return sum(t - x < LATELY for x in self.drops)

    def in_obs(self, t):
        """OBS 的實況場景裡，現在看得到手機的畫面嗎。None＝剛接上或剛斷，還不確定。"""
        if self.silent(t):
            return False
        return self.pulled if t - self.pulled_at >= (READY + self.lag if self.pulled else 2) else None

    def arrived(self):
        """OBS 送回來的畫面已經接到 out，格式也對：現在開播的話，觀眾看到的就是它。"""
        return self.prog.since is not None and self.prog.format_ok() and self.writer == f'b-{self.code}'

    def line(self):
        """線路檢測：看最近 60 秒。手機的位元率設多少這裡不知道，所以只看夠不夠播、穩不穩。"""
        last = [p for p in list(self.points)[-12:] if p['at'] > now() - 65 and p['phone']]
        if not last or self.conn is None:
            return None
        kbps, srt = sum(p['kbps'] for p in last) / len(last), self.conn.kind == 'srt'
        rtt, loss, lost = max(p['rtt'] or 0 for p in last), max(p['loss'] or 0 for p in last), last[-1]['lost'] - last[0]['lost']
        good = kbps >= LINE and (not srt or (rtt <= 200 and loss <= 10 and lost <= 5))
        return {'secs': 5 * len(last), 'good': good, 'slow': kbps < LINE, 'kbps': round(kbps)}


def source(mode, live):
    """送到 Twitch 的那一份從哪裡來。"""
    return live.prog if mode == 'via' else live


def covered(ch, live):
    """按了暫離，而且真的沒有畫面在送：觀眾看到的是離線卡。"""
    return bool(ch['away']) and not live.writer


def takes(mode):
    """手機可以送哪些影像格式。搭配 OBS 時，OBS 會重新編碼，所以 H.265 也可以。"""
    return TWITCH if mode == 'relay' else TWITCH | {'H265'}


def tried(ch):
    return bool(ch['tried'] & TRIED[ch['mode']])


def vanished(ch, live, obs):
    """來源是怎麼不見的：stop＝人停的，lost＝斷線。

    控制頁說 OBS 還在串流的話，它是在重連。直播中停了，又不是人停的，也算斷線：decide 會叫它重新開始。
    控制頁後來也連不到的話，照它最後說的：它跟畫面走同一個網路，常常一起斷。
    """
    src = source(ch['mode'], live)
    told = ch['mode'] == 'via' and obs is not None and (here(obs) or (src.gone is not None and obs.seen > src.gone))
    return 'lost' if told and (obs.streaming or (ch['air'] == 'on' and obs.end not in ('', 'asked'))) else src.how


def here(obs):
    """控制頁現在連得上，可以對它下指令。"""
    return obs is not None and obs.alive and not obs.cut


def decide(ch, live, obs, t, stop_s, lost_s):
    """現在該不該自動做什麼、為什麼。只看手邊的狀態，不碰資料庫和網路。"""
    if ch['mode'] == 'obs':
        return decide_obs(ch, live, obs, t, lost_s)
    via, src, how = ch['mode'] == 'via', source(ch['mode'], live), vanished(ch, live, obs)
    gone = None if src.gone is None else t - src.gone
    if ch['hold'] and gone is not None and (how == 'stop' or gone > HOLD_END):
        return 'free', ''                         # 真的停了，下一次按開始可以自動開播
    if ch['air'] == 'off':
        pushing = src.since is not None and t - src.since >= START and t - src.fresh < 1.5 and src.format_ok() and (not via or live.arrived())
        return ('start', 'auto') if pushing and ch['auto'] and tried(ch) and not ch['hold'] else (None, '')
    if ch['air'] == 'trial':
        if now() - ch['air_at'] > 900 or (gone is not None and src.good_at is not None and gone > 15):
            return 'stop', 'over'
    elif via and gone is not None and here(obs) and obs.end == 'asked':
        return 'stop', 'obs'                      # 在電腦上按了停止串流
    elif not via and ch['solo'] != 2 and here(obs) and obs.streaming and obs.level >= FULL:
        return 'hush', ''                         # 改成只用手機播之後，電腦的 OBS 又回來了。會送回中繼站的不用管：不會搶同一個 Twitch 頻道
    elif gone is not None and gone >= (stop_s if how == 'stop' else lost_s or ch['offair_min'] * 60):
        return 'stop', how
    elif via and gone is not None and here(obs) and obs.level >= FULL and (obs.end in DOWN or (obs.streaming and t - obs.on_at >= ARRIVE)) and (
            t - obs.tried >= obs.wait or (live.pulled and live.pulled_at > obs.tried)):
        return 'again', ''                        # 等夠久了，或是它又拉得到手機的畫面：它的網路好了，不用再等
    return scene(live, obs, t) if via else (None, '')


def apart(live, obs):
    """這一場用不到中繼站：場景是使用者自己的，手機也沒有連上過。

    照自己原本的方式直播，OBS 裡剛好開著控制頁的時候就是這樣。不能動它的場景，會跟對方自己的 NOALBS 搶。
    """
    return obs.own and not live.used


def scene(live, obs, t):
    """照手機的訊號，該不該叫 OBS 換場景。"""
    if apart(live, obs):
        return None, ''
    # 沒有「實況」可以切的話，什麼都不切：不然切到「馬上回來」之後就回不來了
    to = wanted(live, obs.scene, t) if here(obs) and obs.scene in AUTO and 'live' in obs.names and obs.level >= SWITCH else None
    return ('scene', to) if to and to in obs.names and to != obs.scene else (None, '')


def decide_obs(ch, live, obs, t, lost_s):
    """OBS 自己送 Twitch 的走法：有沒有在播，以 OBS 回報的為準。"""
    on = ch['air'] == 'on'
    if obs is None or not obs.alive:
        gone = t - (obs.seen if obs else live.boot)
        return ('stop', 'noobs') if on and gone >= (lost_s or ch['offair_min'] * 60) else (None, '')
    if not obs.known:
        return None, ''
    if obs.streaming != on:
        return 'start' if obs.streaming else 'stop', 'obs'
    return scene(live, obs, t) if on else (None, '')


def left(ch, live, obs, t, stop_s, lost_s):
    """還有幾秒會自動下播。"""
    gone = source(ch['mode'], live).gone
    if ch['air'] != 'on' or ch['mode'] == 'obs' or gone is None:
        return None
    return max(0, round((stop_s if vanished(ch, live, obs) == 'stop' else lost_s or ch['offair_min'] * 60) - (t - gone)))

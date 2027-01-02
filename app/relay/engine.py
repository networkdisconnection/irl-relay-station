"""直播：每秒看一次手機在不在，照規則（live.py）開播、下播、換離線卡，並算出畫面上要顯示的狀態。

播出方式有三種（channels.mode）：
  relay  手機 → 中繼站 → Twitch
  obs    手機 → 中繼站 → 電腦的 OBS → Twitch
  via    手機 → 中繼站 → 電腦的 OBS → 中繼站 → Twitch。電腦連不上 Twitch 的時候用
送到 Twitch 的那一份從哪裡來，叫做來源（source）：relay 是手機，via 是 OBS 送回來的畫面。

取樣要獨立跑，不能跟換設定檔排在一起。換設定檔會等 2 秒以上，混在一起會把「按停止」誤判成「斷訊」。
run() 裡的每一項都是各跑各的。
"""
import asyncio
import calendar
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone

from .errors import Refused
from .live import ARRIVE, BACK, HUMAN, LAG, REWIRE, SILENT, TRIED, TWITCH, Live, apart, covered, decide, here, left, source, takes, tried, vanished
from .loop import every, where
from .mtx import NotApplied
from .obs import AUTO, DOWN, FULL, SWITCH
from .store import now

log = logging.getLogger('live')
mono = time.monotonic
GB = 10 ** 9
TAIPEI = timezone(timedelta(hours=8))
PATIENCE = 12                # 人按了按鈕，叫電腦的 OBS 做一件事：包含等控制頁連回來，最多等這麼久

TURNED_AWAY = re.compile(r'^(\d{4}/\d\d/\d\d \d\d:\d\d:\d\d) .*\[SRT\] \[conn (?!127\.)([^]:]+):\d+\] closed: (passphrase not provided|invalid passphrase|failed to authenticate)', re.M)


def turned_away(path, t):
    """最近 30 秒有哪些裝置連過來卻被拒絕：[(幾秒前, 從哪裡來, 原因)]。

    MediaMTX 只把原因寫在 log 裡，沒有寫是哪一位的，也分不出是手機還是電腦，所以畫面上只能說「有裝置」。
    從 127.0.0.1 來的不算：有人暫離時，轉聲音的程式會一直被拒絕（mtx.py），那是故意的。
    """
    try:
        with open(path, 'rb') as f:
            f.seek(max(0, f.seek(0, 2) - 32768))
            found = TURNED_AWAY.findall(f.read().decode('utf-8', 'replace'))
    except OSError:
        return []
    ago = [(t - calendar.timegm(time.strptime(at, '%Y/%m/%d %H:%M:%S')), who, why) for at, who, why in found]
    return [x for x in ago if 0 <= x[0] <= 30]


def today():
    """流量照台灣的日期算。主機的時區是 UTC。"""
    return datetime.fromtimestamp(now(), TAIPEI)


class Engine:
    def __init__(self, conf, store, api, applier):
        self.conf, self.store, self.core, self.api, self.applier = conf, store, store.core, api, applier
        self.lives, self.listeners, self._tasks, self._used = {}, {}, set(), {}
        self.obs = {}                             # 每個頻道現在的 OBS 控制頁
        self.down, self._n, self.on_start = False, 0, []
        self._refused = 0, []                     # 哪一秒看的、看到什麼
        for (uid,) in self.core.all("SELECT user_id FROM channels WHERE air='off'"):
            store.user(uid).run("UPDATE lives SET ended_at=?, why='restart' WHERE ended_at IS NULL", now())

    # ── 資料 ──

    def channels(self):
        return self.core.all("SELECT c.*,u.nick FROM channels c JOIN users u ON u.id=c.user_id WHERE u.state='active' ORDER BY c.user_id")

    def channel(self, uid):
        ch = self.core.one("SELECT c.*,u.nick FROM channels c JOIN users u ON u.id=c.user_id WHERE u.state='active' AND c.user_id=?", uid)
        if not ch:
            raise Refused('gone', 404)
        return ch

    def live(self, ch):
        uid = ch['user_id']
        if uid not in self.lives:
            live = self.lives[uid] = Live(uid, ch['code'], mono())
            live.prog = Live(uid, ch['code'], mono())
            # 直播中程式重開過：時間軸上，這一場有手機連上或斷線的紀錄，就是連上過
            live.used = ch['air'] == 'on' and self.store.user(uid).val("SELECT 1 FROM events WHERE at>=? AND kind IN ('on','stop','lost')", ch['air_at']) is not None
        return self.lives[uid]

    def set(self, uid, **fields):
        self.core.run(f"UPDATE channels SET {','.join(k + '=?' for k in fields)} WHERE user_id=?", *fields.values(), uid)

    def note(self, uid, kind, /, **info):
        """時間軸上的一件事。"""
        at = now()
        self.store.user(uid).run('INSERT INTO events(at,kind,info) VALUES(?,?,?)', at, kind, json.dumps(info, ensure_ascii=False))
        self.send(uid, {'t': 'event', 'at': at, 'kind': kind, 'info': info})

    def month(self, uid):
        """這個月用了多少，含還沒存進資料庫的。"""
        live, month = self.lives.get(uid), f'{today():%Y-%m}'
        if self._used.get(uid, ('',))[0] != month:
            self._used[uid] = month, self.core.val('SELECT coalesce(sum(rx+tx),0) FROM usage_daily WHERE user_id=? AND day LIKE ?', uid, month + '-%')
        return self._used[uid][1] + (live.rx + live.tx if live else 0)

    def blocked(self, ch):
        if self.store.get('paused') == '1':
            return 'paused'
        if ch['barred'] is not None:              # 站長只暫停這一位
            return 'barred'
        if ch['mode'] != 'obs' and not self.core.val('SELECT 1 FROM targets WHERE user_id=?', ch['user_id']):
            return 'notarget'
        return 'quota' if self.month(ch['user_id']) >= ch['quota_gb'] * GB else None

    # ── 定時的工作 ──

    async def run(self):
        async with asyncio.TaskGroup() as g:
            for seconds, work in (1, self.sample), (1, self.look), (2, self.api.bonded), (2, self.api.roamed), (.5, self.act), (5, self.chart), (60, self.save):
                g.create_task(every(seconds, work))

    async def sample(self):
        """每秒看一次手機在不在，OBS 的畫面有沒有送回來。"""
        try:
            conns = await self.api.conns()
        except Exception:
            self.down = True                      # MediaMTX 重啟的那幾秒會讀不到
            raise
        self.down, pushing, readers = False, {}, {}
        for c in conns:
            if c.state == 'publish':
                pushing[c.path] = c
            elif c.state == 'read' and c.path.startswith('live/') and not c.local:
                readers.setdefault(c.path, []).append(c)
        t = mono()
        for ch in self.channels():
            uid, live, code, obs = ch['user_id'], self.live(ch), ch['code'], self.obs.get(ch['user_id'])
            for kind in live.feed(pushing.get(f'live/{code}'), t):
                self._happened(ch, live, kind)
            for kind in live.prog.feed(pushing.get(f'prog/{code}'), t):
                self._happened_obs(ch, live.prog, kind)
            live.rx, live.prog.rx = live.rx + live.prog.rx, 0      # 流量算在一起
            live.writer = pushing[f'out/{code}'].user if f'out/{code}' in pushing else ''
            if ch['away'] and live.writer and self.applier.ok and not live.lock.locked():
                self.spawn(self._cover(code))     # 按暫離的時候，設定檔沒有馬上換上去。現在換好了，觀眾卻還看得到畫面
            live.lag = LAG if 'via' in (ch['mode'], BACK.get(ch['solo'])) else 0
            live.saw_readers(readers.get(f'live/{code}', []), t, not obs or obs.scene in AUTO)
            if self.listeners.get(uid):
                self.send(uid, self.view(uid))

    def _happened(self, ch, live, kind):
        uid = ch['user_id']
        if kind == 'on':
            self.note(uid, 'on', kind=live.conn.kind)
            self.core.run('UPDATE keys SET used_at=? WHERE name=? AND user_id=?', now(), live.conn.user, uid)
        elif kind in ('stop', 'lost'):
            self.note(uid, kind)
        elif kind in ('toofast', 'late'):
            gone, info = live.id, {}
            if kind == 'late':
                live.cut, info = gone, {'secs': round(live.conn.rtt / 1000)}      # 那時候晚了幾秒
            self.note(uid, kind, **info)
            self.spawn(self.api.kick(lambda c: c.id == gone))
        elif ch['air'] == 'on':
            self.note(uid, kind)

    def _happened_obs(self, ch, prog, kind):
        """OBS 送回來的畫面。不見了要不要記在時間軸，由 act() 決定：人按停止串流的話，不用再說一次。"""
        if kind == 'on':
            self.core.run('UPDATE keys SET used_at=? WHERE name=? AND user_id=?', now(), prog.conn.user, ch['user_id'])
        elif kind == 'toofast':
            self.note(ch['user_id'], kind, by='obs')
            gone = prog.id
            self.spawn(self.api.kick(lambda c: c.id == gone))

    async def look(self):
        """送來的格式、轉推的狀態。跟取樣分開，慢了也不會影響判斷。"""
        self._n += 1
        for ch in self.channels():
            live = self.live(ch)
            for one, path, video in (live, 'live', takes(ch['mode'])), (live.prog, 'prog', TWITCH):
                if one.since is not None and (not one.format_ok(video) or self._n % 10 == 0):
                    one.tracks = await self.api.tracks(f"{path}/{ch['code']}") or one.tracks
                if one.since is not None and one.format_ok(video):
                    one.good_at = mono()
            if self._n % 2 == 0:
                live.saw_forward(await self.api.forward(f"out/{ch['code']}") if ch['air'] != 'off' else None, mono())

    def act(self):
        """自動開播、自動下播、自動切場景。"""
        for ch in self.channels():
            live, uid, obs = self.live(ch), ch['user_id'], self.obs.get(ch['user_id'])
            if obs and obs.alive == obs.missed and (obs.missed or (ch['mode'] == 'obs' and ch['air'] == 'on')):
                obs.missed = not obs.missed       # 直播中，電腦上的控制頁不見了，或又回來了
                self.note(uid, 'noobs' if obs.missed else 'obs')
            t = mono()
            if live.missed != (ch['mode'] == 'via' and ch['air'] == 'on' and t - live.prog.fresh >= SILENT):
                live.missed = not live.missed     # 直播中，OBS 送回來的畫面不見了，或又回來了
                self.note(uid, 'noprog' if live.missed else 'prog')
                if live.missed and (live.prog.since is not None or vanished(ch, live, obs) == 'lost'):        # 人停的不算
                    live.dropped(t)
            what, why = decide(ch, live, obs, t, self.conf.stop_s, self.conf.lost_s)
            live.block = self.blocked(ch) if ch['air'] == 'off' or self.store.get('paused') == '1' or ch['barred'] is not None else None
            over = self.month(uid) >= ch['quota_gb'] * GB
            if over != bool(ch['shut']) and (ch['air'] == 'off' or not over):
                self.set(uid, shut=int(over))     # 正在播的可以播完，下一場才擋
                self.applier.poke()
                if over:
                    self.spawn(self.kick_channel(ch['code']))
            if what == 'free':
                self.set(uid, hold=0)
            elif what and not live.lock.locked() and not (what == 'start' and live.block and why == 'auto'):
                self.spawn(self.do(uid, what, why))

    def chart(self):
        """每 5 秒畫一點。"""
        for ch in self.channels():
            self._point(ch, self.live(ch))

    def save(self):
        """每分鐘把流量存起來，也記下電腦還在拉畫面：90 天沒用的碼會自動停用。關掉程式前也會存一次。"""
        for ch in self.channels():
            self.save_usage(ch)
            for name in {c.user for c in self.live(ch).readers}:
                self.core.run('UPDATE keys SET used_at=? WHERE name=? AND user_id=? AND coalesce(used_at,0)<?', now(), name, ch['user_id'], now() - 3600)

    def _point(self, ch, live):
        on, phone, prog, t, obs = ch['air'] == 'on', live.since is not None, live.prog, mono(), self.obs.get(ch['user_id'])
        if prog.since is not None:                # OBS 送回來的只留在記憶體，試播時看線路夠不夠好
            prog.points.append({'at': now(), 'kbps': round(prog.kbps), 'rtt': prog.conn.rtt, 'loss': prog.loss, 'lost': prog.lost, 'phone': True})
        if not phone and (not on or (obs and apart(live, obs))):
            return
        rates = list(live.rates)
        kbps = round(sum(rates) / len(rates)) if rates else 0
        c = live.conn
        nothing = covered(ch, live) or live.silent(t) or (ch['mode'] == 'via' and prog.silent(t))
        mark = 'card' if on and nothing else 'weak' if live.weak else ''
        p = {'at': now(), 'kbps': kbps, 'low': round(min(rates)) if rates else 0, 'rtt': c and c.rtt, 'loss': c and live.loss,
             'lost': live.lost, 'mark': mark, 'phone': phone}
        live.points.append(p)
        self.store.user(ch['user_id']).run('INSERT OR REPLACE INTO metrics_5s VALUES(?,?,?,?,?,?)', p['at'], kbps, p['rtt'], p['loss'], live.lost, mark)
        self.send(ch['user_id'], {'t': 'point', **p})

    def save_usage(self, ch):
        uid, live = ch['user_id'], self.live(ch)
        rx, tx, live.rx, live.tx = live.rx, live.tx, 0, 0
        if not rx and not tx:
            return
        self.core.run('INSERT INTO usage_daily VALUES(?,?,?,?) ON CONFLICT DO UPDATE SET rx=rx+excluded.rx, tx=tx+excluded.tx', uid, f'{today():%Y-%m-%d}', rx, tx)
        self.store.user(uid).run('UPDATE lives SET rx=rx+?, tx=tx+? WHERE ended_at IS NULL', rx, tx)
        before = self._used.pop(uid, None)
        after, cap = self.month(uid), ch['quota_gb'] * GB
        if before and before[0] == self._used[uid][0] and before[1] < .8 * cap <= after:
            self.note(uid, 'quota80')

    # ── 使用者按的，和自動做的 ──

    async def do(self, uid, what, by='me'):
        if by == 'me' and what not in ('start', 'trial', 'tried', 'stop', 'away', 'back', 'solo', 'pc', 'rewire'):
            raise Refused('what')
        live = self.live(self.channel(uid))
        async with live.lock:
            ch = self.channel(uid)                # 等的時候可能已經變了，重讀一次
            await getattr(self, f'_{what}')(ch, live, by)
        if self.listeners.get(uid):
            self.send(uid, self.view(uid))

    async def _switch(self, uid, fields, back=None):
        """改資料庫，再等設定檔生效。沒生效時退回比較安全的那一邊，背景會繼續試。"""
        self.set(uid, **fields)
        try:
            await self.applier.apply()
        except NotApplied:
            if back:
                self.set(uid, **back)
                self.applier.poke()
            raise Refused('notlive', 503) from None

    async def choose(self, uid, mode, back=False):
        """換播出方式，沒在播的時候才行。已經在送的這一次，不會因為換了就自動播出去。back：沒生效的話換回來。"""
        async with self.live(self.channel(uid)).lock:
            ch, live = self.channel(uid), self.live(self.channel(uid))
            if ch['air'] != 'off':
                raise Refused('onair', 409)
            await self._switch(uid, {'mode': mode, 'hold': int(source(mode, live).since is not None)}, {'mode': ch['mode']} if back else None)
            if mode == 'via':                     # 剛剛在寫 out 的是手機的畫面，要踢掉。不然 OBS 接上之前，觀眾會先看到它
                await self.api.kick(lambda c: c.user == f"w-{ch['code']}")

    async def _start(self, ch, live, by):
        uid, via, me = ch['user_id'], ch['mode'] == 'via', by in HUMAN
        if ch['air'] == 'on':
            if via and me and live.prog.silent(mono()):
                await self._call(ch, live, live.arrived)               # 還在播，只是 OBS 斷了或停了：叫它再送一次
            return
        if by == 'obs':                           # 使用者直接在電腦的 OBS 按了開始
            self.set(uid, air='on', air_at=now())
            return self._began(uid, 'obs', by)
        why = self.blocked(ch)
        if not why and (me or not via):
            why = 'nophone' if live.since is None else None if live.format_ok(takes(ch['mode'])) else 'format'
        if why:
            raise Refused(why, 409)
        if ch['mode'] == 'obs':
            obs = self._obs(uid)
            if obs.level < FULL:
                raise Refused('obslevel', 409)
            await self._order(uid, 'scene', self._best(live, obs))
            await self._order(uid, 'start')
            self.set(uid, air='on', air_at=now())
        else:
            if via and me:
                await self._call(ch, live, live.arrived)
            await self._switch(uid, {'air': 'on', 'air_at': now(), 'away': 0, 'hold': 0}, {'air': 'off', 'hold': 1})
        self._began(uid, ch['mode'], 'obs' if via and not me else by)

    async def _call(self, ch, live, there):
        """叫電腦的 OBS 把畫面送回來，等到 there()。等不到就叫它停：不能讓它一直在送，這裡卻說沒在播。已經在播的話，讓它繼續試。"""
        uid = ch['user_id']
        obs = self.obs.get(uid)
        if here(obs) and obs.level >= SWITCH:
            await self._order(uid, 'scene', self._best(live, obs))
        if live.prog.silent(mono()):
            if self._obs(uid).streaming:          # 它以為自己在送。重新開始，才會馬上重連
                await self._order(uid, 'stop')
            await self._order(uid, 'start')
        until = time.monotonic() + ARRIVE
        while not there():
            bad = live.prog.since is not None and live.prog.wrong()
            if bad or time.monotonic() > until:
                if ch['air'] != 'on':
                    await self._quiet(uid)
                raise Refused('badprog' if bad else 'noprog', 409)
            await asyncio.sleep(.1)

    async def _quiet(self, uid):
        """叫 OBS 不要再送。做不到就算了：已經下播，觀眾看不到。"""
        obs = self.obs.get(uid)
        if here(obs) and obs.streaming and obs.level >= FULL:
            try:
                await obs.order('stop')
            except Refused as e:
                log.info('OBS 沒有停下來：%s', e.code)

    def _began(self, uid, mode, by):
        self.store.user(uid).run('INSERT INTO lives(started_at,mode) VALUES(?,?)', now(), mode)
        self.note(uid, 'start', by=by)
        live = self.lives[uid]
        live.drops.clear()
        live.used = live.since is not None
        for listen in self.on_start:
            listen(uid)

    def _obs(self, uid):
        obs = self.obs.get(uid)
        if not obs or not obs.alive:
            raise Refused('noobs', 409)
        return obs

    async def _order(self, uid, what, role=''):
        """人按的：叫電腦的 OBS 做一件事。控制頁剛好斷線的話，等它連回來再說一次，不用請人再按。

        網路斷了幾秒又好的時候，控制頁的消息常常要再過幾秒才會到（docs/decisions.md）。已經 15 秒沒有消息的，就不等了。
        """
        until = time.monotonic() + PATIENCE
        while True:
            obs = self._obs(uid)
            before = obs.reports
            if before and not obs.cut:
                try:
                    return await obs.order(what, role)
                except Refused as e:              # 有消息，只是沒有照做的話，再說一次也一樣
                    if e.code != 'noobs' or obs.reports > before:
                        raise
            while self.obs.get(uid) is obs and obs.reports == before:
                if time.monotonic() > until:
                    raise Refused('noobs', 409)
                await asyncio.sleep(.05)

    def _best(self, live, obs):
        """人說要播手機的畫面。OBS 還沒拉到的話是一片黑，先放馬上回來，拉到了會自動切過去。"""
        return 'live' if live.in_obs(mono()) or 'brb' not in obs.names or 'live' not in obs.names or apart(live, obs) else 'brb'

    async def _scene(self, ch, live, to):
        """自動切場景。這段時間裡，人可能已經自己切走了，所以再看一次。"""
        obs = self._obs(ch['user_id'])
        if obs.scene in AUTO and obs.scene != to:
            await obs.order('scene', to)

    async def _solo(self, ch, live, by):
        """電腦掛了：這一場改成由中繼站直接送手機的畫面。手機不會被踢。"""
        if ch['mode'] == 'relay':
            return
        why = self.blocked({**ch, 'mode': 'relay'}) or ('nophone' if live.since is None else None)
        if why:
            raise Refused(why, 409)
        uid = ch['user_id']
        fields = {'mode': 'relay', 'solo': next(n for n, mode in BACK.items() if mode == ch['mode']), 'air': 'on',
                  'air_at': ch['air_at'] if ch['air'] == 'on' else now(), 'away': 0, 'hold': 0}
        await self._switch(uid, fields, {k: ch[k] for k in fields})
        if ch['air'] != 'on':
            self._began(uid, 'relay', by)
        self.note(uid, 'solo')

    async def _pc(self, ch, live, by):
        """電腦好了：這一場改回播 OBS 送回來的畫面。OBS 還沒開始串流的話，順便叫它開始。"""
        if ch['solo'] != 2:
            return
        await self._call(ch, live, lambda: not live.prog.silent(mono()) and live.prog.format_ok())
        live.drops.clear()                        # 人說電腦好了，就從頭算
        await self._switch(ch['user_id'], {'mode': 'via', 'solo': 0, 'away': 0}, {'mode': 'relay', 'solo': 2, 'away': ch['away']})
        self.note(ch['user_id'], 'pc')

    async def _again(self, ch, live, by):
        """OBS 的畫面不見了，不是人停的，這一場也還沒結束：叫它重新開始，不等它自己重連（docs/decisions.md）。

        每失敗一次，電腦上就多一個錯誤視窗，所以越等越久。
        """
        obs = self._obs(ch['user_id'])
        if self.down or ch['air'] != 'on' or ch['mode'] != 'via' or live.prog.since is not None or not (obs.streaming or obs.end in DOWN):
            return                                # 排隊的時候，畫面回來了，或人已經結束直播、改用手機
        log.warning('OBS %s，叫它重新開始', '斷線' if obs.streaming else '自己停了')
        if obs.streaming:
            await obs.order('stop')
        obs.tried, obs.wait = mono(), min(obs.wait * 2 or 5, 60)
        await obs.order('start')

    async def _hush(self, ch, live, by):
        """兩邊會搶同一個 Twitch 頻道，所以讓 OBS 停下來。"""
        await self._obs(ch['user_id']).order('stop')
        self.note(ch['user_id'], 'hush')

    async def _trial(self, ch, live, by):
        """試播：送到 Twitch 的測試模式，觀眾看不到。"""
        if ch['air'] != 'off':
            raise Refused('onair', 409)
        if ch['mode'] == 'obs':                   # Twitch 那一段是 OBS 自己送的，這裡試不到
            raise Refused('what')
        why = self.blocked(ch)
        if why:
            raise Refused(why, 409)
        source(ch['mode'], live).good_at = None
        await self._switch(ch['user_id'], {'air': 'trial', 'air_at': now(), 'away': 0}, {'air': 'off'})
        self.note(ch['user_id'], 'trial')

    async def _tried(self, ch, live, by):
        """試播完成。之後按開始才會自動開播；現在還在推的這一次不算。"""
        uid, src = ch['user_id'], source(ch['mode'], live)
        if ch['mode'] == 'obs' or src.good_at is None or mono() - src.good_at > 600:
            raise Refused('noprog' if ch['mode'] == 'via' else 'nophone', 409)
        await self._switch(uid, {'air': 'off' if ch['air'] == 'trial' else ch['air'], 'tried': ch['tried'] | TRIED[ch['mode']], 'hold': int(src.since is not None)})
        self.note(uid, 'tried')
        if ch['mode'] == 'via':
            await self._quiet(uid)

    async def _stop(self, ch, live, by):
        """by：me＝使用者按的；chat＝聊天室的指令；stop、lost＝等太久自動下播；over＝試播結束；paused＝站長暫停；obs、noobs＝OBS 停了或不見了。"""
        uid = ch['user_id']
        if ch['air'] == 'off' or (source(ch['mode'], live).since is not None and by in ('stop', 'lost')):      # 剛好在這一刻連回來了，就不下播
            return
        if ch['mode'] == 'obs':
            if by in HUMAN:
                await self._order(uid, 'stop')
            self._ended(ch, by)
            return self.set(uid, air='off')
        mode = BACK.get(ch['solo'], ch['mode'])
        src = source(mode, live)
        # 還在送，或是自己按下播時只是斷訊、等等會自己連回來：不能又自動播出去
        hold = int(src.since is not None or (by in HUMAN and vanished({'mode': mode, 'air': 'off'}, live, self.obs.get(uid)) == 'lost'))
        if ch['air'] == 'on':
            self._ended(ch, by)
        try:
            await self._switch(uid, {'air': 'off', 'away': 0, 'hold': hold, 'mode': mode, 'solo': 0})
        finally:
            if mode == 'via' and by != 'obs':
                await self._quiet(uid)

    def _ended(self, ch, by):
        self.save_usage(ch)
        self.store.user(ch['user_id']).run('UPDATE lives SET ended_at=?, why=? WHERE ended_at IS NULL', now(), by)
        self.note(ch['user_id'], 'end', by=by)

    async def _away(self, ch, live, by):
        """有 OBS：切到暫離的場景。只用手機：先拿掉轉聲音程式的權限，再踢掉它，觀眾馬上看到離線卡，手機的連線不受影響。"""
        if ch['air'] != 'on' or covered(ch, live):
            return
        obs = self.obs.get(ch['user_id'])
        # OBS 的畫面會經過中繼站的話，就算控制頁不在，也可以由這裡換成離線卡
        if ch['mode'] == 'obs' or (ch['mode'] == 'via' and here(obs) and obs.level >= SWITCH and 'away' in obs.names):
            was = obs and obs.scene
            await self._order(ch['user_id'], 'scene', 'away')
            if was != 'away':                     # 在聊天室連打兩次，只記一次
                self.note(ch['user_id'], 'away', by=by)
            return
        await self._switch(ch['user_id'], {'away': 1})
        for _ in range(5):                        # 要確認真的沒有畫面在送，才能說「已暫離」
            if not await self._cover(ch['code']):
                break
            await asyncio.sleep(.2)
        else:
            raise Refused('notlive', 503)
        live.writer = ''
        # OBS 會送回來，卻切不了它的場景：寫出原因，不然對方只覺得「進不了暫離」
        why = {} if ch['mode'] != 'via' else {'card': 'noobs' if not here(obs) else 'obslevel' if obs.level < SWITCH else 'noscene'}
        self.note(ch['user_id'], 'away', by=by, **why)

    async def _cover(self, code):
        """踢掉轉聲音的程式，觀眾馬上看到離線卡。回傳踢了幾條。"""
        return await self.api.kick(lambda c: c.path == f'out/{code}' and c.state == 'publish')

    async def _back(self, ch, live, by):
        if ch['away']:
            await self._switch(ch['user_id'], {'away': 0}, {'away': 1})
        elif ch['mode'] != 'relay' and ch['air'] == 'on':
            obs = self._obs(ch['user_id'])
            was = obs.scene
            await self._order(ch['user_id'], 'scene', self._best(live, obs))
            if was in AUTO:                       # 本來就沒有離開
                return
        else:
            return
        self.note(ch['user_id'], 'back', by=by)

    async def _rewire(self, ch, live, by):
        """踢掉 OBS 的拉流連線，OBS 會自己重連。

        在聊天室下指令的人看不到「直播」頁，也常常是看到畫面破了就打。所以做了也沒有用的時候不做，並寫出原因：
        觀眾會白白看到十秒的「馬上回來」。網頁上的按鈕不擋，那裡看得到現在的狀況。
        """
        t = mono()
        if by == 'chat':
            if ch['mode'] == 'relay':
                raise Refused('norewire', 409)
            if t - live.rewired < REWIRE:         # 先看這個：剛踢掉的這幾秒，OBS 本來就不在
                raise Refused('rewired', 429)
            if live.since is None:
                raise Refused('nophone', 409)
            if live.silent(t) or live.weak or live.frozen:
                raise Refused('phoneweak', 409)
            if not live.readers:
                raise Refused('noread', 409)
        live.rewired, mine = t, {c.id for c in live.readers}
        await self.api.kick(lambda c: c.id in mine)
        self.note(ch['user_id'], 'rewire', by=by)

    async def kick_key(self, name):
        """作廢一把碼之後踢線。要先確認設定檔生效再踢，不然它會用舊的碼連回來。"""
        await self.api.kick(lambda c: c.user == name)
        await asyncio.sleep(5)
        await self.api.kick(lambda c: c.user == name)

    async def kick_later(self, names):
        """作廢了，設定檔卻沒有馬上換上去。applier 會一直試，等到成功了再踢，不然正在用的那條連線會一直留著。"""
        while True:
            try:
                await self.applier.apply()
                break
            except NotApplied:
                pass
        await asyncio.gather(*map(self.kick_key, names))

    async def kick_channel(self, code):
        await self.api.kick(lambda c: c.path in (f'live/{code}', f'prog/{code}', f'out/{code}'))

    # ── 畫面上看到的 ──

    def state(self, ch, live, t):
        """由上往下，第一個符合的就用。「這一頁斷線了」由瀏覽器自己判斷。"""
        relay, via, on, obs = ch['mode'] == 'relay', ch['mode'] == 'via', ch['air'] == 'on', self.obs.get(ch['user_id'])
        obs = obs if obs and obs.alive else None
        src = source(ch['mode'], live)
        if not on:
            if ch['air'] == 'trial':
                return 'trial'
            if relay:
                return 'ready'
            if via and obs and obs.streaming and live.prog.silent(t) and t - obs.on_at > ARRIVE:
                return 'astray'                   # OBS 說它在串流，這裡卻沒有收到：地址沒設好，或是直接送到 Twitch 了
            return 'obs0' if not obs and src.since is None else 'nophone' if live.since is None else 'ready'
        if ch['mode'] == 'obs' and not obs:
            return 'noobs'
        if not ch['mode'] == 'obs' and live.forward == 'error' and t - live.forward_since > 5:
            return 'twitch'
        if covered(ch, live) or (obs and not relay and obs.scene == 'away'):
            return 'away'
        stuck = via and obs and obs.end in DOWN and obs.level < FULL         # OBS 停了，這裡又不能叫它開始：請人去電腦上按
        if ch['mode'] != 'obs' and src.since is None and (stuck or vanished(ch, live, self.obs.get(ch['user_id'])) == 'stop'):
            return 'ending'
        if via and src.silent(t):
            return 'noprog'
        if via and src.wrong():
            return 'badprog'
        if live.silent(t):
            return 'lost' if relay or live.used else 'absent'
        if live.wrong(takes(ch['mode'])):
            return live.wrong(takes(ch['mode']))
        if obs and not relay and (obs.scene == 'brb' or (obs.scene in AUTO and live.in_obs(t) is False)):
            waited = t - max(live.pulled_at, live.flow or t)
            return 'nopull' if not live.pulled and waited > 60 else 'join'      # 手機好了，OBS 還在接；一分鐘還沒接上，就是電腦那邊有問題
        return 'frozen' if live.frozen else 'low' if live.weak else 'ok'

    def refused(self, ch, live, t):
        """等手機或 OBS 的時候，有沒有裝置剛剛被拒絕。nopass：沒有帶 passphrase，或是不對；bonded：同時用兩個網路的手機沒有帶；badcode：連線碼不對。"""
        waiting = [x.gone for x in (live, source(ch['mode'], live)) if x.since is None]
        if not waiting or ch['air'] == 'on':
            return None
        if self._refused[0] != now():             # 每秒最多看一次 log
            self._refused = now(), turned_away(self.conf.logs / 'mediamtx.log', now())
        why = [(who, w) for ago, who, w in self._refused[1] if ago < t - min(waiting) and (live.since is None or who != self.api.bond)]       # 連上之前的，已經解決了。自己的手機連上了，聚合的就是別人的
        if not why or ch['air'] == 'off' and any(c['air'] == 'trial' for c in self.channels()):
            return None                           # 別人正在試播的話，多半是那一位的手機
        keyless = {who == self.api.bond and 'not provided' in w for who, w in why if 'passphrase' in w}      # 會檢查到 passphrase，就表示連線碼是對的
        return 'badcode' if not keyless else 'nopass' if False in keyless else 'bonded'

    def drops(self, ch):
        """電腦和中繼站之間，最近斷線過幾次。只用手機播的話，沒有這一段。"""
        return self.live(ch).lately(mono()) if ch['mode'] != 'relay' else 0

    def view(self, uid):
        """給前端的狀態。每個欄位都是明確列出來的，沒有任何碼、金鑰、IP。"""
        ch = self.channel(uid)
        live, t = self.live(ch), mono()
        prog = self._numbers(live.prog)
        pull = live.readers[0] if live.readers else None
        obs = pull and {'rtt': pull.rtt and round(pull.rtt), 'resent': pull.resent and round(pull.resent, 1), 'wait': pull.wait, 'moves': pull.moves}
        o = self.obs.get(uid)
        return {
            't': 'state', 'at': now(), 'state': self.state(ch, live, t), 'mode': ch['mode'], 'air': ch['air'],
            'since': ch['air_at'] if ch['air'] == 'on' else None, 'auto': bool(ch['auto']), 'tried': tried(ch), 'hold': bool(ch['hold']),
            'gone': None if live.gone is None else round(t - live.gone), 'left': left(ch, live, self.obs.get(uid), t, self.conf.stop_s, self.conf.lost_s),
            'phone': self._numbers(live, takes(ch['mode'])), 'refused': self.refused(ch, live, t),
            'prog': prog and {**prog, 'line': live.prog.line() if ch['air'] != 'on' else None},
            'obs': obs, 'drops': self.drops(ch), 'out': live.forward, 'block': live.block, 'reason': ch['barred'] or '', 'solo': BACK.get(ch['solo']),
            'pc': self._ready_pc(uid, ch['mode']),
            # 剛連上、還沒回報過的不算：那一兩秒會說成「OBS 不允許從這裡開始直播」
            'agent': o and o.alive and o.known and {'scene': o.scene, 'streaming': o.streaming, 'full': o.level >= FULL} or None,
            'line': live.line() if ch['air'] != 'on' else None, 'backup': self.conf.rtmps_open,
            'used': {'live': self._session(uid, live), 'month': self.month(uid), 'quota': ch['quota_gb'] * GB}}

    def _numbers(self, x, video=TWITCH):
        """手機，或 OBS 送回來的畫面，現在的速度和格式。"""
        c, tracks = x.conn, x.tracks or {}
        return c and {
            'kind': c.kind, 'nets': c.nets, 'moves': c.moves, 'kbps': round(x.kbps), 'wait': c.wait, 'rtt': c.rtt and round(c.rtt), 'loss': None if x.loss is None else round(x.loss, 1),
            'lost': x.lost if c.packets else None, 'size': next((s for s in tracks.values() if s), None), 'tracks': sorted(tracks),
            'ok': x.format_ok(video), 'wrong': x.wrong(video)}

    def _ready_pc(self, uid, mode):
        """要用 OBS 的話，電腦設定過了沒有。要送回中繼站的，還要有送畫面用的那一把碼。只補了一個控制頁的不算：那台電腦拉不到畫面。"""
        need = {'obs': "kind='agent' AND bundle!=''", 'via': "kind='publish' AND bundle!=''"}.get(mode)
        return not need or self.core.val(f'SELECT 1 FROM keys WHERE user_id=? AND {need} AND revoked_at IS NULL', uid) is not None

    def _session(self, uid, live):
        saved = self.store.user(uid).val('SELECT rx+tx FROM lives WHERE ended_at IS NULL ORDER BY id DESC')
        return None if saved is None else saved + live.rx + live.tx

    # ── 推給開著的網頁 ──

    def listen(self, uid):
        q = asyncio.Queue(maxsize=50)
        self.listeners.setdefault(uid, set()).add(q)
        return q

    def unlisten(self, uid, q):
        self.listeners.get(uid, set()).discard(q)

    def send(self, uid, message):
        for q in self.listeners.get(uid, ()):
            if q.full():                          # 對方收得太慢：丟掉舊的，狀態只有最新的才有用
                q.get_nowait()
            q.put_nowait(message)

    def close(self, uid):
        """停用帳號、登出：開著的網頁馬上斷開。還有登入的那幾頁會自己連回來。"""
        for q in self.listeners.pop(uid, ()):     # 先拿掉：之後的訊息不能把這個通知擠出去
            while not q.empty():
                q.get_nowait()
            q.put_nowait(None)

    def attach(self, uid, obs):
        """控制頁連上來了。同時只接受一個，舊的由網頁那邊斷開。"""
        old, self.obs[uid] = self.obs.get(uid), obs
        if old:
            obs.missed = old.missed
            if old.key == obs.key:
                obs.follow(old)
            elif old.alive:
                self.note(uid, 'obs2')

    def forget(self, uid):
        """帳號刪除了。"""
        self.close(uid)
        for d in self.lives, self._used, self.obs:
            d.pop(uid, None)

    def spawn(self, work):
        """在背景做，出錯只記錄。"""
        async def run():
            try:
                await work
            except Refused as e:
                log.info('自動的動作沒有做：%s', e.code)
            except Exception as e:
                log.error('背景的工作失敗：%s', where(e))
        task = asyncio.ensure_future(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

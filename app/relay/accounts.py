"""帳號、註冊、邀請、登入狀態、各種碼。

使用者能做的事，一律以登入的那個人為準；這裡的函式都要給 uid，沒有「改別人」的入口。
"""
import re
import sqlite3
import time
from collections import deque
from contextlib import suppress

from .chat import NAME
from .crypt import digest, token
from .errors import Refused
from .mail import Codes, Mail
from .store import now

LOGIN = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{2,31}')
HOUR, DAY = 3600, 86400
SESSION = 30 * DAY
FRESH = 15 * 60          # 產生碼、設平台金鑰：超過這麼久沒輸入密碼，就要再輸入一次
# 自己註冊的。擋程式的是 Cloudflare 的驗證，這幾個是它擋不住時的上限
GUESTS, DAILY, NEARBY = 300, 50, 5       # 只註冊、還不能直播的最多幾個人；一天最多幾個人註冊；同一個網段一天最多幾個
ASKS, PACE = 5, 30       # 一個人一天最多送出幾次申請、一小時最多做幾個動作
PREFIX = {'publish': 'p', 'read': 'o', 'agent': 'a', 'overlay': 'v', 'loc': 'g'}


def clean(text, most, wrong='text'):
    """使用者填的文字：去掉控制字元和頭尾空白。顯示時前端一律用 textContent。"""
    text = ''.join(c for c in str(text) if c.isprintable()).strip()
    if not text or len(text) > most:
        raise Refused(wrong)
    return text


class Throttle:
    """猜錯太多次就要等，越錯等越久，但不會永久鎖住。"""

    def __init__(self, free, first, most, clock=time.monotonic):
        self._free, self._first, self._most, self._clock, self._bad = free, first, most, clock, {}

    def check(self, who):
        left = self._bad.get(who.lower(), (0, 0))[1] - self._clock()
        if left > 0:
            raise Refused('wait', 429, seconds=int(left) + 1)

    def failed(self, who):
        who = who.lower()
        count = min(self._bad.pop(who, (0, 0))[0] + 1, 99)
        wait = min(self._most, self._first * 2 ** (count - self._free)) if count >= self._free else 0
        self._bad[who] = (count, self._clock() + wait)
        while len(self._bad) > 1000:         # 有人拿一堆不存在的帳號來試：只記最近的
            self._bad.pop(next(iter(self._bad)))

    def passed(self, who):
        self._bad.pop(who.lower(), None)


class Accounts:
    def __init__(self, conf, store, vault, passwords):
        self.conf, self.store, self.core, self.vault, self.passwords = conf, store, store.core, vault, passwords
        # 以帳號為主：錯 5 次之後每次等 30 秒，最長 5 分鐘。
        # IP 只是輔助，而且放很寬：VPN 的出口很多人共用，不能因為一個人猜錯就擋掉所有人
        self.throttle, self.by_net, self._paced = Throttle(5, 30, 300), Throttle(30, 5, 60), {}
        self.mail, self.codes, self._told = Mail(conf), Codes(), 0
        self.core.run('INSERT INTO nodes(id,host) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET host=excluded.host', conf.node_id, conf.node_host)

    # ── 名額 ──

    def slots(self):
        """最多讓幾個人直播，在管理頁可以改。還沒接受邀請的也算，暫停直播的不算。"""
        return int(self.store.get('slots', self.conf.max_users))

    def full(self):
        return self.core.val("SELECT count(*) FROM users u JOIN channels c ON c.user_id=u.id WHERE u.state IN ('invited','active') AND c.barred IS NULL") >= self.slots()

    def _seat(self):
        if self.full():
            raise Refused('full', 409)

    def _channel(self, uid):
        self.core.run('INSERT INTO channels(user_id,code,node_id,pub_pass,read_pass) VALUES(?,?,?,?,?)', uid, token(8), self.conf.node_id,
                      self.vault.seal(token(40), f'{uid}:pub'), self.vault.seal(token(40), f'{uid}:read'))

    # ── 自己註冊、申請直播 ──

    def joinable(self, net):
        """人數還沒滿，才可以註冊。"""
        count, day = self.core.val, now() - DAY
        if (count("SELECT count(*) FROM users WHERE state='guest'") >= GUESTS or count("SELECT count(*) FROM audit_log WHERE action='join' AND at>?", day) >= DAILY
                or count("SELECT count(*) FROM audit_log WHERE action='join' AND at>? AND net=?", day, net) >= NEARBY):
            raise Refused('crowd', 429)

    async def join(self, login, password, email):
        """自己註冊的人只能看看：沒有頻道，沒有連線碼，也沒有自己的檔案。email 要先確認過是本人的。回傳 uid。"""
        self._free(login)                         # 算雜湊很花力氣，已經有人用的名稱就不用算了
        hashed = await self._new_password(password, login)
        with self.core.tx():
            self._free(login)
            if self.by_email(email):              # 同一個驗證碼在兩個地方一起用
                raise Refused('code')
            return self.core.run("INSERT INTO users(login,nick,pw,email,state,created_at,seen_at) VALUES(?,?,?,?,'guest',?,?)", login, login, hashed, email, now(), now()).lastrowid

    def pace(self, uid):
        """只註冊的人每做一個動作就來問一次。改密碼和再輸入密碼都很花主機的力氣，不能讓誰一直做，害別人登不進來。"""
        t, last = now(), self._paced.setdefault(uid, deque(maxlen=PACE))
        if len(last) == PACE and t - last[0] < HOUR:
            raise Refused('wait', 429, seconds=HOUR - t + last[0])
        last.append(t)

    def ask(self, uid, twitch, about, contact, lang):
        """申請直播。還在等的、沒有通過的，都可以改了再送一次。"""
        if not NAME.fullmatch(str(twitch)):
            raise Refused('room')
        about = clean(' '.join(str(about).split()), 300, 'about')
        # 有 Email 就聯絡得到，其他的方式可以不填
        contact = '' if not str(contact).strip() and self.email(uid) else clean(contact, 100, 'contact')
        if self.core.val("SELECT count(*) FROM audit_log WHERE action='ask' AND actor=? AND at>?", f'u{uid}', now() - DAY) >= ASKS:
            raise Refused('later', 429)
        self.core.run("""INSERT INTO asks(user_id,at,lang,twitch,about,contact) VALUES(?,?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET
            at=excluded.at, lang=excluded.lang, twitch=excluded.twitch, about=excluded.about, contact=excluded.contact, answer='', reason='', answered_at=NULL""",
                      uid, now(), lang, str(twitch), about, contact)

    def approve(self, uid, region):
        """讓只註冊的人可以直播：這時候才有頻道和自己的檔案。不一定要先申請；申請過的話，填的頻道名稱、用的語言順便設定好。"""
        if region not in ('out', 'cn'):
            raise Refused('region')
        with self.core.tx():
            self._seat()
            if self.core.run("UPDATE users SET state='active', region=? WHERE id=? AND state='guest'", region, uid).rowcount != 1:
                raise Refused('gone', 404)
            self.core.run("UPDATE asks SET answer='yes', reason='', answered_at=? WHERE user_id=?", now(), uid)
            self._channel(uid)
        ask = self.core.one('SELECT lang,twitch FROM asks WHERE user_id=?', uid)
        # 沒有申請過，就不知道對方看哪一種中文。人在中國大陸的先當作簡體，其他的等對方打開網頁時才知道
        known = {'lang': ask['lang'], 'twitch': ask['twitch']} if ask else {'lang': 'cn'} if region == 'cn' else {}
        for k, v in {**known, 'china': region == 'cn'}.items():
            self.store.keep(uid, k, v)

    @staticmethod
    def _why(reason):
        """站長寫給對方看的原因，可以不寫。"""
        return clean(' '.join(str(reason).split()), 200) if str(reason).strip() else ''

    def refuse(self, uid, reason):
        """不同意申請。"""
        if self.core.run("UPDATE asks SET answer='no', reason=?, answered_at=? WHERE user_id=? AND answer=''", self._why(reason), now(), uid).rowcount != 1:
            raise Refused('gone', 404)

    def bar(self, uid, reason):
        """先暫停一個人的直播。帳號、設定和連線碼都留著，還是可以登入。"""
        if self.core.run('UPDATE channels SET barred=? WHERE user_id=? AND barred IS NULL', self._why(reason), uid).rowcount != 1:
            raise Refused('gone', 404)

    def unbar(self, uid):
        with self.core.tx():
            if self.core.val('SELECT barred FROM channels WHERE user_id=?', uid) is None:
                raise Refused('gone', 404)
            self._seat()
            self.core.run('UPDATE channels SET barred=NULL WHERE user_id=?', uid)

    def desk(self):
        """有新的申請，通知寄到哪個信箱：站長在管理頁填的。沒有填，就寄到 .env 寫的那一個。"""
        return self.store.get('notice') or self.conf.owner

    async def report(self):
        """有新的申請，寄信告訴站長。上一封還沒滿 10 分鐘的話先等等，這段時間裡的合成一封。寄不出去的話，之後再試。"""
        t = now()
        new = self.core.all("SELECT u.login,a.at FROM asks a JOIN users u ON u.id=a.user_id WHERE a.answer='' AND a.at>? AND a.at<? ORDER BY a.at", int(self.store.get('told_at', 0)), t)
        if not new or not self.mail.ready or not self.desk() or t - self._told < 600:
            return
        self._told, names = t, '、'.join(r['login'] for r in new[:10]) + ('……' if len(new) > 10 else '')
        with suppress(Refused):
            await self.mail.send(self.desk(), 'tw', 'asked', n=len(new), names=names, link=f'https://{self.conf.admin_host}/')
            self.store.put('told_at', new[-1]['at'])

    def answered(self, uid, what):
        """能不能直播有了結果，寄信告訴對方：yes 可以、no 不同意申請、stop 暫停。沒有 Email 的人，登入之後看得到。"""
        u = self.core.one('SELECT u.email,u.login,u.state,a.lang,a.reason,c.barred FROM users u LEFT JOIN asks a ON a.user_id=u.id LEFT JOIN channels c ON c.user_id=u.id WHERE u.id=?', uid)
        lang = (self.store.setting(uid, 'lang') if u['state'] != 'guest' else None) or u['lang'] or 'tw'
        self.mail.soon(u['email'], lang, what, login=u['login'], reason={'no': u['reason'], 'stop': u['barred']}.get(what), link=f'https://{self.conf.live_host}/')

    # ── Email ──

    def email(self, uid):
        return self.core.val('SELECT email FROM users WHERE id=?', uid)

    def by_email(self, email):
        return self.core.one('SELECT id,login,state FROM users WHERE email=?', email)

    def set_email(self, uid, email):
        """已經確認過是本人的。回傳原本的。"""
        old = self.email(uid)
        try:
            self.core.run('UPDATE users SET email=? WHERE id=?', email, uid)
        except sqlite3.IntegrityError:            # 寄出驗證碼之後，別的帳號先用了
            raise Refused('code') from None
        return old

    # ── 邀請和重設 ──

    def invite(self, nick, region='out'):
        """建立帳號和頻道，回傳 (uid, 邀請碼)。對方接受之前，不會出現在設定檔裡。"""
        nick = clean(nick, 24)
        if region not in ('out', 'cn'):
            raise Refused('region')
        with self.core.tx():
            self._seat()
            uid = self.core.run('INSERT INTO users(nick,region,created_at) VALUES(?,?,?)', nick, region, now()).lastrowid
            self._channel(uid)
            code = self._ticket(uid, 'invite', 72 * HOUR)
        self.store.user(uid)
        return uid, code

    def reinvite(self, uid):
        """還沒接受邀請：給新的邀請。已經有帳號：給重設密碼的連結。舊的連結都作廢。"""
        state = self.core.val('SELECT state FROM users WHERE id=?', uid)
        if state not in ('invited', 'active', 'guest'):
            raise Refused('gone', 404)
        kind = 'invite' if state == 'invited' else 'reset'
        with self.core.tx():
            self.core.run('DELETE FROM tickets WHERE user_id=? AND kind=?', uid, kind)
            return kind, self._ticket(uid, kind, 72 * HOUR)

    def link(self, kind, code, region='out'):
        """權杖放在 # 後面：不會送到伺服器，也不會經過 Cloudflare 的 log。"""
        base = f'https://{self.conf.live_host}'
        if region == 'cn' and self.conf.direct_open:
            base = f'https://{self.conf.node_host}:{self.conf.web_port}'
        return f"{base}/{ {'invite': 'i', 'reset': 'r', 'phone': 'm', 'agent': 'agent', 'overlay': 'o'}[kind] }#{code}"

    def _ticket(self, uid, kind, seconds, device=''):
        code = token(32)
        self.core.run('INSERT INTO tickets(hash,user_id,kind,device,created_at,expires_at) VALUES(?,?,?,?,?,?)', digest(code), uid, kind, device, now(), now() + seconds)
        return code

    def look(self, kind, code):
        """連結還能不能用。過期、用過、不存在，回答都一樣。"""
        row = self.core.one("""SELECT t.user_id uid, t.device, u.nick, u.region, u.login FROM tickets t JOIN users u ON u.id=t.user_id
            WHERE t.hash=? AND t.kind=? AND t.used_at IS NULL AND t.expires_at>? AND u.state!='disabled'""", digest(str(code)), kind, now())
        if not row:
            raise Refused('link', 410)
        return row

    def _spend(self, code):
        if self.core.run('UPDATE tickets SET used_at=? WHERE hash=? AND used_at IS NULL AND expires_at>?', now(), digest(str(code)), now()).rowcount != 1:
            raise Refused('link', 410)

    async def accept(self, code, login, password):
        """接受邀請：自己設帳號和密碼。回傳 uid。"""
        uid = self.look('invite', code)['uid']
        hashed = await self._new_password(password, login)
        with self.core.tx():
            self._free(login)
            self._spend(code)
            self.core.run("UPDATE users SET login=?, pw=?, state='active' WHERE id=?", login, hashed, uid)
        return uid

    async def reset(self, code, password):
        row = self.look('reset', code)
        hashed = await self._new_password(password, row['login'])
        with self.core.tx():
            self._spend(code)
            self._replace(row['uid'], hashed)
        self.throttle.passed(row['login'])
        return row['uid']

    async def forgot(self, email, password):
        """忘記密碼，自己用 Email 重設。email 要先確認過是本人的。回傳 uid。"""
        row = self.by_email(email)
        if not row or row['state'] not in ('active', 'guest'):
            raise Refused('code')
        hashed = await self._new_password(password, row['login'])
        with self.core.tx():
            self._replace(row['id'], hashed)
        for who in row['login'], email:
            self.throttle.passed(who)
        return row['id']

    async def change_password(self, uid, password, keep):
        """登入以後換密碼。keep：現在這個登入狀態留著。"""
        hashed = await self._new_password(password, self.core.val('SELECT login FROM users WHERE id=?', uid))
        with self.core.tx():
            self._replace(uid, hashed, keep)

    def _replace(self, uid, hashed, keep=''):
        """換密碼：其他裝置全部登出，還沒用掉的重設連結也一起失效。"""
        self.core.run('UPDATE users SET pw=? WHERE id=?', hashed, uid)
        self.core.run('DELETE FROM sessions WHERE user_id=? AND hash!=?', uid, keep)
        self.core.run("DELETE FROM tickets WHERE user_id=? AND kind='reset'", uid)

    @staticmethod
    def _fit(login, password):
        """帳號和密碼的格式。"""
        if not LOGIN.fullmatch(str(login)):
            raise Refused('login')
        if not 12 <= len(str(password)) <= 128 or str(password).lower() == str(login).lower():
            raise Refused('password')

    def _free(self, login):
        if self.core.val('SELECT 1 FROM users WHERE login=?', login):
            raise Refused('taken', 409)

    async def _new_password(self, password, login):
        self._fit(login, password)
        return await self.passwords.hash(str(password))

    # ── 登入 ──

    async def login(self, login, password, net=''):
        """login：帳號或 Email。猜錯的次數分開算，不然看得出哪個 Email 是哪個帳號的。"""
        login = str(login).strip().lower()[:254]
        self.throttle.check(login)
        self.by_net.check(net)
        row = self.core.one(f"SELECT id,pw FROM users WHERE {'email' if '@' in login else 'login'}=? AND state IN ('active','guest')", login)
        if not await self.passwords.check(row and row['pw'], str(password)[:128]):
            self.throttle.failed(login)
            self.by_net.failed(net)
            raise Refused('wrong', 401)
        self.throttle.passed(login)
        return row['id']

    async def again(self, uid, sid_hash, password):
        """再輸入一次密碼，接下來 15 分鐘可以產生碼、設平台金鑰。"""
        who = f'again {uid}'          # 跟登入分開算：別人亂猜這個帳號時，不能害本人也不能操作
        self.throttle.check(who)
        if not await self.passwords.check(self.core.val('SELECT pw FROM users WHERE id=?', uid), str(password)[:128]):
            self.throttle.failed(who)
            raise Refused('wrong', 401)
        self.throttle.passed(who)
        self.core.run('UPDATE sessions SET auth_at=? WHERE hash=?', now(), sid_hash)

    def phone_login(self, code):
        """Moblin 內建瀏覽器的第一次登入。只能操作直播，不能改設定，也看不到碼。"""
        row = self.look('phone', code)
        self._spend(code)
        return row['uid'], row['device']

    def open_session(self, uid, scope='full', device=''):
        sid, t = token(43), now()
        self.core.run('INSERT INTO sessions(hash,user_id,scope,csrf,device,created_at,seen_at,auth_at,expires_at) VALUES(?,?,?,?,?,?,?,?,?)',
                      digest(sid), uid, scope, token(32), device, t, t, t if scope == 'full' else 0, t + SESSION)
        self.core.run('UPDATE users SET seen_at=? WHERE id=?', t, uid)
        return sid

    def session(self, sid):
        """登入狀態不綁 IP：開關 VPN 會換 IP，不能因此被登出。"""
        if not sid or len(sid) != 43:
            return None
        row = self.core.one("""SELECT s.hash,s.scope,s.csrf,s.device,s.seen_at,s.auth_at,s.user_id uid,u.state FROM sessions s JOIN users u ON u.id=s.user_id
            WHERE s.hash=? AND s.expires_at>? AND u.state IN ('active','guest')""", digest(sid), now())
        if row and now() - row['seen_at'] > HOUR:
            self.core.run('UPDATE sessions SET seen_at=?, expires_at=? WHERE hash=?', now(), now() + SESSION, row['hash'])
            self.core.run('UPDATE users SET seen_at=? WHERE id=?', now(), row['uid'])
        return row

    def close_session(self, sid_hash):
        self.core.run('DELETE FROM sessions WHERE hash=?', sid_hash)

    # ── 各種碼 ──

    def new_key(self, uid, kind, label, bundle=''):
        """明文只在這裡出現一次，資料庫只存雜湊。"""
        name, secret = PREFIX[kind] + token(7), token(32)
        self.core.run('INSERT INTO keys(user_id,kind,name,hash,label,bundle,created_at) VALUES(?,?,?,?,?,?,?)',
                      uid, kind, name, digest(secret), clean(label, 40), bundle, now())
        return name, secret

    def new_computer(self, uid, label, back=False):
        """一台電腦要三把：拉畫面、控制 OBS、浮層。OBS 要把做好的畫面送回來的話，多一把。作廢時一起作廢。回傳 {種類: (帳號, 明文)}。"""
        with self.core.tx():
            out = {'read': self.new_key(uid, 'read', label)}
            for kind in ('agent', 'overlay', 'publish') if back else ('agent', 'overlay'):
                out[kind] = self.new_key(uid, kind, label, out['read'][0])
        return out

    def new_phone_code(self, uid, device):
        return self._ticket(uid, 'phone', 72 * HOUR, device)

    def keys(self, uid):
        return [dict(r) for r in self.core.all(
            "SELECT kind,name,label,created_at,used_at FROM keys WHERE user_id=? AND bundle='' AND revoked_at IS NULL ORDER BY id", uid)]

    def revoke(self, uid, name):
        """只動得到自己的。別人的和不存在的，回答一樣。回傳 {帳號: 種類}，第一個是被點名的那一把。"""
        rows = self.core.all('SELECT name,kind FROM keys WHERE user_id=? AND (name=? OR bundle=?) AND revoked_at IS NULL ORDER BY id', uid, str(name), str(name))
        if not rows or rows[0]['name'] != name:
            raise Refused('nokey', 404)
        with self.core.tx():
            self.core.run('UPDATE keys SET revoked_at=? WHERE user_id=? AND (name=? OR bundle=?) AND revoked_at IS NULL', now(), uid, name, name)
            for table in ('sessions', 'tickets'):            # 那支手機的瀏覽器也一起登出
                self.core.run(f'DELETE FROM {table} WHERE user_id=? AND device=?', uid, name)
        return {r['name']: r['kind'] for r in rows}

    def renew(self, uid):
        """整個頻道重設：所有的碼作廢，兩把 passphrase 都換新的。"""
        with self.core.tx():
            self.core.run('UPDATE keys SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL', now(), uid)
            for table in ('sessions', 'tickets'):
                self.core.run(f"DELETE FROM {table} WHERE user_id=? AND device!=''", uid)
            self.core.run('UPDATE channels SET pub_pass=?, read_pass=? WHERE user_id=?',
                          self.vault.seal(token(40), f'{uid}:pub'), self.vault.seal(token(40), f'{uid}:read'), uid)

    def by_key(self, kind, secret):
        """浮層碼、控制碼、定位碼：一把只對應一個人，而且只能做那一件事。"""
        row = self.core.one("""SELECT k.user_id uid,k.name,k.used_at FROM keys k JOIN users u ON u.id=k.user_id
            WHERE k.hash=? AND k.kind=? AND k.revoked_at IS NULL AND u.state='active'""", digest(str(secret)), kind)
        if not row:
            raise Refused('key', 401)
        self.touch(row['name'], row['used_at'])
        return row

    def valid(self, name):
        """這把碼還能不能用。開著的控制頁和浮層會一直來問：作廢或停用帳號後就會斷開，一直開著也算有在用。"""
        row = self.core.one("""SELECT k.used_at FROM keys k JOIN users u ON u.id=k.user_id
            WHERE k.name=? AND k.revoked_at IS NULL AND u.state='active'""", name)
        if row:
            self.touch(name, row['used_at'])
        return row is not None

    def touch(self, name, used_at=0):
        if now() - (used_at or 0) > HOUR:
            self.core.run('UPDATE keys SET used_at=? WHERE name=?', now(), name)

    def disable(self, uid):
        """停用帳號：所有裝置登出，沒用掉的連結作廢。推流由呼叫的人換設定檔、踢線。"""
        with self.core.tx():
            if self.core.run("UPDATE users SET state='disabled' WHERE id=? AND state!='disabled'", uid).rowcount != 1:
                raise Refused('gone', 404)
            self.core.run('DELETE FROM sessions WHERE user_id=?', uid)
            self.core.run('DELETE FROM tickets WHERE user_id=?', uid)
            self.core.run("UPDATE channels SET air='off', away=0, hold=0 WHERE user_id=?", uid)

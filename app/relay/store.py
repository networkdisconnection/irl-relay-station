"""SQLite。core.db 放帳號和產生設定檔要用的東西；user-<編號>.db 放那位使用者自己的一切。

處理使用者的請求時，只會打開那個人自己的檔案，所以程式寫錯也讀不到別人的。時間一律存 UTC 的秒數。
"""
import json
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

CORE = ["""
CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE nodes(
  id TEXT PRIMARY KEY, host TEXT NOT NULL, cap_mbps INTEGER NOT NULL DEFAULT 42,
  state TEXT NOT NULL DEFAULT 'ok', seen_at INTEGER);
CREATE TABLE users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,                      -- 編號不重複使用，刪掉的人不會跟新的人撞檔名
  login TEXT UNIQUE COLLATE NOCASE, nick TEXT NOT NULL, pw TEXT,
  state TEXT NOT NULL DEFAULT 'invited' CHECK(state IN ('invited','active','disabled')),
  region TEXT NOT NULL DEFAULT 'out' CHECK(region IN ('out','cn')),
  created_at INTEGER NOT NULL);
CREATE TABLE channels(
  user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  code TEXT NOT NULL UNIQUE,                                 -- 出現在 DNS 查詢和 streamid 裡，所以用亂數，不用暱稱
  node_id TEXT NOT NULL REFERENCES nodes(id),
  mode TEXT NOT NULL DEFAULT 'relay' CHECK(mode IN ('relay','obs')),
  pub_pass TEXT NOT NULL, read_pass TEXT NOT NULL,           -- 用主金鑰加密
  quota_gb INTEGER NOT NULL DEFAULT 300,
  air TEXT NOT NULL DEFAULT 'off' CHECK(air IN ('off','trial','on')), air_at INTEGER,
  away INTEGER NOT NULL DEFAULT 0,
  solo INTEGER NOT NULL DEFAULT 0,                           -- 電腦掛了，這一場先改成只用手機播。下播後回到 OBS
  auto INTEGER NOT NULL DEFAULT 1,                           -- 在手機按開始就開播
  tried INTEGER NOT NULL DEFAULT 0,                          -- 試播完成過。還沒的話，按開始不會自動開播
  shut INTEGER NOT NULL DEFAULT 0,                           -- 這個月的流量用完了：不收手機，也不給 OBS 拉
  hold INTEGER NOT NULL DEFAULT 0,                           -- 手動下播後，手機還在推：等它停了才恢復自動開播
  offair_min INTEGER NOT NULL DEFAULT 10 CHECK(offair_min IN (5,10,30)),
  card TEXT NOT NULL DEFAULT 'landscape' CHECK(card IN ('landscape','portrait')));
CREATE TABLE keys(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  kind TEXT NOT NULL CHECK(kind IN ('publish','read','agent','overlay','loc')),
  name TEXT NOT NULL UNIQUE, hash TEXT NOT NULL UNIQUE, label TEXT NOT NULL,
  bundle TEXT NOT NULL DEFAULT '',                           -- 同一台電腦的幾把碼：第一把的名稱。作廢時一起作廢
  created_at INTEGER NOT NULL, used_at INTEGER, revoked_at INTEGER);
CREATE INDEX keys_user ON keys(user_id, kind);
CREATE TABLE targets(
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, platform TEXT NOT NULL CHECK(platform IN ('twitch')),
  secret TEXT NOT NULL, last4 TEXT NOT NULL, updated_at INTEGER NOT NULL, PRIMARY KEY(user_id, platform));
CREATE TABLE sessions(
  hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  scope TEXT NOT NULL CHECK(scope IN ('full','phone')), csrf TEXT NOT NULL,
  device TEXT NOT NULL DEFAULT '',                           -- 哪支手機的瀏覽器。作廢那支手機時一起登出
  created_at INTEGER NOT NULL, seen_at INTEGER NOT NULL, auth_at INTEGER NOT NULL, expires_at INTEGER NOT NULL);
CREATE TABLE tickets(                                        -- 邀請、重設密碼、手機登入碼：只能用一次
  hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  kind TEXT NOT NULL CHECK(kind IN ('invite','reset','phone')), device TEXT NOT NULL DEFAULT '',
  created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, used_at INTEGER);
CREATE TABLE usage_daily(
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, day TEXT NOT NULL,
  rx INTEGER NOT NULL DEFAULT 0, tx INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(user_id, day));
CREATE TABLE config_versions(ver INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL, ok INTEGER);
CREATE TABLE audit_log(
  id INTEGER PRIMARY KEY, at INTEGER NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
  target TEXT NOT NULL DEFAULT '', net TEXT NOT NULL DEFAULT '');      -- net 只有國家和前三段，不存完整 IP
""", """
-- v1.3.0：播出方式多了 via，OBS 把做好的畫面送回中繼站，由中繼站送 Twitch。SQLite 改不了 CHECK，所以整張表重做
CREATE TABLE channels_new(
  user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  code TEXT NOT NULL UNIQUE, node_id TEXT NOT NULL REFERENCES nodes(id),
  mode TEXT NOT NULL DEFAULT 'relay' CHECK(mode IN ('relay','obs','via')),
  pub_pass TEXT NOT NULL, read_pass TEXT NOT NULL,
  quota_gb INTEGER NOT NULL DEFAULT 300,
  air TEXT NOT NULL DEFAULT 'off' CHECK(air IN ('off','trial','on')), air_at INTEGER,
  away INTEGER NOT NULL DEFAULT 0,
  solo INTEGER NOT NULL DEFAULT 0,                           -- 這一場先改成只用手機播：1＝下播後回到 obs，2＝回到 via
  auto INTEGER NOT NULL DEFAULT 1,                           -- 手機按開始就開播；via 是在 OBS 按開始串流就開播
  tried INTEGER NOT NULL DEFAULT 0,                          -- 試播過了沒有，手機和 OBS 分開記：1＝手機的畫面，2＝OBS 送回來的
  shut INTEGER NOT NULL DEFAULT 0,
  hold INTEGER NOT NULL DEFAULT 0,                           -- 下播之後，畫面還在送過來：等它停了才恢復自動開播
  offair_min INTEGER NOT NULL DEFAULT 10 CHECK(offair_min IN (5,10,30)),
  card TEXT NOT NULL DEFAULT 'landscape' CHECK(card IN ('landscape','portrait')));
INSERT INTO channels_new SELECT user_id,code,node_id,mode,pub_pass,read_pass,quota_gb,air,air_at,away,solo,auto,tried,shut,hold,offair_min,card FROM channels;
DROP TABLE channels;
ALTER TABLE channels_new RENAME TO channels;
""", """
-- v1.7.0：任何人都可以自己註冊（guest），但只能看看，要直播得先申請。一樣是改不了 CHECK，整張表重做。
-- 其他的表都指著 users，所以升級的時候外鍵要關著（見 DB），不然 DROP TABLE 會把大家的資料一起刪掉
CREATE TABLE users_new(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  login TEXT UNIQUE COLLATE NOCASE, nick TEXT NOT NULL, pw TEXT,
  state TEXT NOT NULL DEFAULT 'invited' CHECK(state IN ('guest','invited','active','disabled')),
  region TEXT NOT NULL DEFAULT 'out' CHECK(region IN ('out','cn')),
  created_at INTEGER NOT NULL,
  seen_at INTEGER NOT NULL DEFAULT 0);                       -- 上次來的時間。只註冊、很久沒來的會自動刪除
INSERT INTO users_new SELECT id,login,nick,pw,state,region,created_at,created_at FROM users;
DELETE FROM sqlite_sequence WHERE name='users_new';          -- 編號接著原本的往下排，不能從現在最大的開始：刪掉的人的編號不能再用
INSERT INTO sqlite_sequence SELECT 'users_new',seq FROM sqlite_sequence WHERE name='users';
DROP TABLE users;
ALTER TABLE users_new RENAME TO users;
CREATE TABLE asks(                                           -- 直播的申請，一個人一份。同意之後也留著，才知道怎麼聯絡對方
  user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  at INTEGER NOT NULL, lang TEXT NOT NULL CHECK(lang IN ('tw','cn')),
  twitch TEXT NOT NULL, about TEXT NOT NULL, contact TEXT NOT NULL,
  answer TEXT NOT NULL DEFAULT '' CHECK(answer IN ('','yes','no')), reason TEXT NOT NULL DEFAULT '', answered_at INTEGER);
""", """
-- v1.8.0：Email。自己註冊的一定有，而且確認過是本人的；受邀請的人可以不填。一個 Email 只能有一個帳號
ALTER TABLE users ADD COLUMN email TEXT;                     -- 一律小寫
CREATE UNIQUE INDEX users_email ON users(email);
""", """
-- v1.9.0：站長可以先暫停一個人的直播，帳號、設定和連線碼都留著。NULL＝可以直播；不是 NULL＝暫停中，內容是寫給對方看的原因，可以是空的
ALTER TABLE channels ADD COLUMN barred TEXT;
"""]

USER = ["""
CREATE TABLE settings(k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE features(name TEXT PRIMARY KEY, enabled INTEGER NOT NULL, place TEXT NOT NULL, opt TEXT NOT NULL);
CREATE TABLE lives(
  id INTEGER PRIMARY KEY, started_at INTEGER NOT NULL, ended_at INTEGER, mode TEXT NOT NULL, why TEXT,
  rx INTEGER NOT NULL DEFAULT 0, tx INTEGER NOT NULL DEFAULT 0);
CREATE TABLE metrics_5s(at INTEGER PRIMARY KEY, kbps INTEGER NOT NULL, rtt REAL, loss REAL, lost INTEGER, mark TEXT NOT NULL DEFAULT '');
CREATE TABLE metrics_1m(at INTEGER PRIMARY KEY, kbps INTEGER NOT NULL, low INTEGER NOT NULL, rtt REAL, loss REAL, lost INTEGER);
CREATE TABLE events(id INTEGER PRIMARY KEY, at INTEGER NOT NULL, kind TEXT NOT NULL, info TEXT NOT NULL DEFAULT '{}');
CREATE INDEX events_at ON events(at);
"""]


def now():
    return int(time.time())


class DB:
    def __init__(self, path, steps, sync='NORMAL'):
        self.path = Path(path)
        self.con = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        self.con.row_factory = sqlite3.Row
        os.chmod(self.path, 0o600)
        for pragma in ('journal_mode=WAL', 'foreign_keys=OFF', 'busy_timeout=5000', f'synchronous={sync}'):
            self.con.execute(f'PRAGMA {pragma}')
        self._upgrade(steps)                      # 外鍵要在這之後才打開：重做一張表的時候，會先刪掉舊的那一張
        self.con.execute('PRAGMA foreign_keys=ON')

    def _upgrade(self, steps):
        have = self.val('PRAGMA user_version')
        if have > len(steps):
            raise SystemExit(f'{self.path.name} 是比較新的版本建立的，這一版程式不能開')
        if 0 < have < len(steps):
            self.copy(self.path.with_name(f'{self.path.name}.before-v{len(steps)}'))
        for n in range(have, len(steps)):
            try:
                self.con.executescript(f'BEGIN IMMEDIATE;{steps[n]};PRAGMA user_version={n + 1};')
                if self.one('PRAGMA foreign_key_check'):
                    raise sqlite3.IntegrityError(f'{self.path.name} 升級到第 {n + 1} 版之後，有資料對不起來')
                self.con.execute('COMMIT')
            except sqlite3.Error:
                if self.con.in_transaction:
                    self.con.execute('ROLLBACK')
                self.con.close()
                raise

    def copy(self, to):
        """正在使用中也能複製出完整的一份。"""
        Path(to).unlink(missing_ok=True)
        self.con.execute('VACUUM INTO ?', (str(to),))
        os.chmod(to, 0o600)

    def all(self, sql, *args):
        return self.con.execute(sql, args).fetchall()

    def one(self, sql, *args):
        return self.con.execute(sql, args).fetchone()

    def val(self, sql, *args):
        row = self.one(sql, *args)
        return row[0] if row else None

    def run(self, sql, *args):
        return self.con.execute(sql, args)

    @contextmanager
    def tx(self):
        """整段一起成功或一起取消。裡面不能有 await。"""
        self.con.execute('BEGIN IMMEDIATE')
        try:
            yield self
        except BaseException:
            self.con.execute('ROLLBACK')
            raise
        self.con.execute('COMMIT')


class Store:
    def __init__(self, root):
        self.root = Path(root)
        # 作廢一把碼之後就算馬上斷電，重開也不能讓它復活，所以 core 每次都寫進磁碟
        self.core = DB(self.root / 'core.db', CORE, 'FULL')
        self._users = {}
        for uid in self.uids():
            self.user(uid)

    def uids(self):
        """有自己檔案的人。只註冊、還沒通過申請的沒有。"""
        return [uid for (uid,) in self.core.all("SELECT id FROM users WHERE state!='guest'")]

    def user(self, uid):
        uid = int(uid)
        if uid not in self._users:
            self._users[uid] = DB(self.root / f'user-{uid}.db', USER)
        return self._users[uid]

    def files(self):
        """備份用：檔名和對應的資料庫。"""
        return {db.path.name: db for db in [self.core, *self._users.values()]}

    def forget(self, uid):
        """刪掉一個人：core 裡的資料跟著 users 一起刪，自己的檔案整個刪掉。"""
        if db := self._users.pop(uid, None):
            db.con.close()
        self.core.run('DELETE FROM users WHERE id=?', uid)
        for f in self.root.glob(f'user-{int(uid)}.db*'):
            f.unlink()

    def get(self, k, default=None):
        v = self.core.val('SELECT v FROM meta WHERE k=?', k)
        return default if v is None else v

    def put(self, k, v):
        self.core.run('INSERT INTO meta VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v', k, str(v))

    def setting(self, uid, k, default=None):
        v = self.user(uid).val('SELECT v FROM settings WHERE k=?', k)
        return default if v is None else json.loads(v)

    def keep(self, uid, k, v):
        self.user(uid).run('INSERT INTO settings VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v', k, json.dumps(v, ensure_ascii=False))

    def audit(self, actor, action, target='', net=''):
        self.core.run('INSERT INTO audit_log(at,actor,action,target,net) VALUES(?,?,?,?,?)', now(), actor, action, target, net)

    def close(self):
        for db in self.files().values():
            db.con.close()

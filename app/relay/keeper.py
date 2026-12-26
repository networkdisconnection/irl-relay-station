"""定時的工作：每天備份、刪掉過期的資料、清掉超過 24 小時的 log、確認「馬上回來」的影片都在。"""
import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

from . import backup
from .loop import every
from .store import now

log = logging.getLogger('keeper')
TAIPEI = timezone(timedelta(hours=8))
DAY = 86400


def trim_log(path, half=DAY // 2, most=3 << 20):
    """MediaMTX 的 log 有完整 IP，最多留 24 小時：每 12 小時把現在的內容移到 .1，蓋掉更舊的。
    有人一直亂連時會長得很快，所以超過 3 MB 就提早移，不然 16 MB 的空間會滿。

    MediaMTX 一直開著這個檔案往後寫，所以用「複製後清空」，不能改名。
    """
    mark, size = path.with_name(path.name + '.at'), path.stat().st_size if path.exists() else 0
    if mark.exists() and time.time() - mark.stat().st_mtime < half and size <= most:
        return
    if path.exists() and (mark.exists() or size > most):
        path.with_name(path.name + '.1').write_bytes(path.read_bytes())
        with open(path, 'r+b') as f:
            f.truncate(0)
    mark.touch()


def sweep(store):
    """保存期限到了就刪。回傳設定檔要不要重新產生。"""
    t, core = now(), store.core
    core.run('DELETE FROM sessions WHERE expires_at<?', t)
    core.run('DELETE FROM tickets WHERE expires_at<? OR used_at<?', t, t - 7 * DAY)
    core.run('DELETE FROM audit_log WHERE at<?', t - 180 * DAY)
    core.run('DELETE FROM usage_daily WHERE day<?', f'{datetime.fromtimestamp(t - 730 * DAY, TAIPEI):%Y-%m-%d}')
    core.run('DELETE FROM keys WHERE revoked_at<?', t - 90 * DAY)
    # 90 天沒用的碼就停用。一台電腦的三把當作一組，有一把在用就都留著
    stale = core.run("""UPDATE keys SET revoked_at=? WHERE revoked_at IS NULL AND iif(bundle='',name,bundle) IN (
        SELECT iif(bundle='',name,bundle) FROM keys WHERE revoked_at IS NULL GROUP BY 1 HAVING max(coalesce(used_at,created_at))<?)""", t, t - 90 * DAY).rowcount
    # 自己註冊之後就沒再來的。還在等審核的留著
    core.run("DELETE FROM users WHERE state='guest' AND seen_at<? AND id NOT IN (SELECT user_id FROM asks WHERE answer='')", t - 30 * DAY)
    for uid in store.uids():
        db = store.user(uid)
        db.run("""INSERT OR IGNORE INTO metrics_1m SELECT at/60*60, avg(kbps), min(kbps), avg(rtt), avg(loss), max(lost)
            FROM metrics_5s WHERE at<? GROUP BY at/60""", t // 60 * 60)
        db.run('DELETE FROM metrics_5s WHERE at<?', t - 7 * DAY)
        db.run('DELETE FROM metrics_1m WHERE at<?', t - 90 * DAY)
        db.run('DELETE FROM events WHERE at<?', t - 90 * DAY)
        db.run('DELETE FROM lives WHERE ended_at<?', t - 730 * DAY)
    for f in store.root.glob('*.db.before-v*'):       # 更新時留下的舊資料庫，裡面可能還有已經刪掉的人
        if t - f.stat().st_mtime > 14 * DAY:
            f.unlink()
    return stale > 0


class Keeper:
    def __init__(self, conf, store, vault, applier):
        self.conf, self.store, self.vault, self.applier, self._done = conf, store, vault, applier, None

    async def run(self):
        async with asyncio.TaskGroup() as g:      # 分開跑：清 log 出錯，不能害備份也沒做
            g.create_task(every(60, self.trim))
            g.create_task(every(60, self.applier.tidy))
            g.create_task(every(60, self.tick))

    def trim(self):
        trim_log(self.conf.logs / 'mediamtx.log')

    async def tick(self):
        """每天台灣時間 04:00 備份。主機的時區是 UTC，所以時間在這裡自己算。"""
        t = datetime.now(TAIPEI)
        if t.hour != 4 or self._done == t.date():
            return
        self._done = t.date()
        if sweep(self.store):
            self.applier.poke()
        try:
            log.warning('備份好了：%s', await asyncio.to_thread(backup.make, self.conf, self.vault.key_id))
        except SystemExit as e:
            log.error('%s', e)

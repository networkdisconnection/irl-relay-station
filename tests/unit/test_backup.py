"""備份、還原、保存期限。"""
import io
import json
import os
import subprocess
import tarfile
import time
import unittest
from dataclasses import replace

from support import KEY, Conn, Phone, World
from relay import backup, keeper
from relay.crypt import Vault
from relay.store import Store


def repack(data, change):
    """改掉備份裡的內容，再包回去。"""
    with tarfile.open(fileobj=io.BytesIO(data)) as t:
        files = {m.name: t.extractfile(m).read() for m in t.getmembers()}
    change(files)
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w:gz') as t:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            t.addfile(info, io.BytesIO(content))
    return out.getvalue()


class Backup(World):
    def on_disk(self):
        return {p.name: p.read_bytes() for p in self.conf.db.iterdir() if p.is_file()}

    async def test_there_and_back(self):
        f = await self.user()
        data = backup.pack(self.conf.db, self.vault.key_id)
        await self.admin('disable', who=f.uid)
        await self.admin('delete', who=f.uid)
        self.store.close()
        backup.check(self.conf, self.vault.key_id, io.BytesIO(data))
        backup.commit(self.conf)
        self.store = Store(self.conf.db)
        self.assertEqual(self.store.core.val('SELECT login FROM users'), 'amy')
        self.assertEqual(self.vault.open(self.store.core.val('SELECT secret FROM targets'), f'{f.uid}:twitch'), KEY)
        self.assertTrue((self.conf.db / '.before-restore' / 'core.db').exists())

    async def test_only_one_user(self):
        f, g = await self.user(), await self.user('bob')
        for x, note in (f, 'before'), (g, 'before'):
            self.store.user(x.uid).run("INSERT INTO events(at,kind) VALUES(1,?)", note)
        data = backup.pack(self.conf.db, self.vault.key_id)
        for x in f, g:
            self.store.user(x.uid).run("UPDATE events SET kind='after' WHERE at=1")
        self.store.core.run("UPDATE users SET nick='改過' WHERE id=?", f.uid)
        with self.assertRaises(SystemExit):
            backup.check(self.conf, self.vault.key_id, io.BytesIO(data), '99')
        self.assertFalse((self.conf.db / '.restore').exists())
        self.store.close()
        backup.check(self.conf, self.vault.key_id, io.BytesIO(data), str(f.uid))
        backup.commit(self.conf, str(f.uid))
        self.store = Store(self.conf.db)
        self.assertEqual([self.store.user(x.uid).val('SELECT kind FROM events WHERE at=1') for x in (f, g)], ['before', 'after'])
        self.assertEqual(self.store.core.val('SELECT nick FROM users WHERE id=?', f.uid), '改過')          # 帳號那邊沒有動
        self.assertFalse((self.conf.db / '.restore').exists())

    async def test_refused_without_touching_anything(self):
        await self.user()
        good = backup.pack(self.conf.db, self.vault.key_id)
        self.store.core.run('PRAGMA wal_checkpoint(TRUNCATE)')
        before = self.on_disk()
        cases = {
            '另一把主金鑰': (good, Vault(os.urandom(32)).key_id), '不是備份': (b'hello', self.vault.key_id), '空的': (b'', self.vault.key_id),
            '沒解密': (b'age-encryption.org/v1\n...', self.vault.key_id), '少一半': (good[:len(good) // 2], self.vault.key_id),
            '內容被改': (repack(good, lambda f: f.update({'core.db': f['core.db'][:-1] + b'x'})), self.vault.key_id),
            '多一個檔案': (repack(good, lambda f: f.update({'../../evil': b'x'})), self.vault.key_id),
            '沒有清單': (repack(good, lambda f: f.pop('manifest.json')), self.vault.key_id),
            '少了帳號資料庫': (repack(good, lambda f: f.pop('core.db')), self.vault.key_id),
            '資料庫壞了': (repack(good, self._broken_db), self.vault.key_id)}
        for name, (data, key_id) in cases.items():
            with self.assertRaises(SystemExit, msg=name):
                backup.check(self.conf, key_id, io.BytesIO(data))
            self.assertEqual(self.on_disk(), before, name)
            with self.assertRaises(SystemExit, msg=name):
                backup.commit(self.conf)
            self.assertEqual(self.on_disk(), before, name)

    def _broken_db(self, files):
        import hashlib
        files['core.db'] = files['core.db'][:4096] + b'\0' * 4096 + files['core.db'][8192:]
        m = json.loads(files['manifest.json'])
        m['files']['core.db'] = hashlib.sha256(files['core.db']).hexdigest()
        files['manifest.json'] = json.dumps(m).encode()

    async def test_encrypted_with_age(self):
        f = await self.user()
        subprocess.run(['age-keygen', '-o', self.root / 'id'], check=True, capture_output=True)
        public = subprocess.run(['age-keygen', '-y', self.root / 'id'], check=True, capture_output=True, text=True).stdout.strip()
        conf = replace(self.conf, age_recipient=public)
        for n in range(16):
            (self.conf.backups / f'irl-relay-202601{n + 1:02}-040000.tar.gz.age').write_text('old')
        name = backup.make(conf, self.vault.key_id)
        path = self.conf.backups / name
        self.assertEqual(path.stat().st_mode & 0o777, 0o640)
        self.assertEqual(len(list(self.conf.backups.iterdir())), 14)
        blob = path.read_bytes()
        self.assertTrue(blob.startswith(b'age-encryption.org/'))
        for secret in f.code, KEY:
            self.assertNotIn(secret.encode(), blob)
        plain = subprocess.run(['age', '-d', '-i', self.root / 'id', path], check=True, capture_output=True).stdout
        for secret in KEY, f.secret, f.setup['srt']['passphrase'], base(self.rawkey):         # 解密之後，秘密還是加密或雜湊過的
            self.assertNotIn(secret.encode(), b''.join(self.unpack(plain)))
        self.assertEqual(backup.check(conf, self.vault.key_id, io.BytesIO(plain))['key_id'], self.vault.key_id)

    def unpack(self, plain):
        with tarfile.open(fileobj=io.BytesIO(plain)) as t:
            return [t.extractfile(m).read() for m in t.getmembers()]

    async def test_no_recipient_no_backup(self):
        with self.assertRaises(SystemExit):
            backup.make(self.conf, self.vault.key_id)
        self.assertFalse(list(self.conf.backups.iterdir()))


def base(raw):
    import base64
    return base64.b64encode(raw).decode()


class Keeping(World):
    async def test_retention(self):
        f = await self.user()
        db, core, t = self.store.user(f.uid), self.store.core, int(self.clock)
        day = 86400
        for age in 1, 8, 91, 731:
            db.run('INSERT INTO metrics_5s(at,kbps) VALUES(?,?)', t - age * day, age)
            db.run('INSERT INTO metrics_1m(at,kbps,low) VALUES(?,?,?)', t - age * day - 3600, age, 1)
            db.run("INSERT INTO events(at,kind) VALUES(?,'on')", t - age * day)
            db.run("INSERT INTO lives(started_at,ended_at,mode) VALUES(?,?,'relay')", t - age * day, t - age * day)
        core.run("INSERT INTO audit_log(at,actor,action) VALUES(?,'x','old')", t - 181 * day)
        for version, age in (2, 15), (3, 13):                              # 更新時留下的舊資料庫，兩個星期後就刪
            old = self.conf.db / f'core.db.before-v{version}'
            old.touch()
            os.utime(old, (t - age * day, t - age * day))
        keeper.sweep(self.store)
        self.assertEqual([p.name for p in self.conf.db.glob('*.before-*')], ['core.db.before-v3'])
        self.assertEqual([r[0] for r in db.all('SELECT kbps FROM metrics_5s')], [1])
        self.assertEqual(db.val('SELECT count(*) FROM metrics_1m WHERE at<?', t - 90 * day), 0)
        self.assertEqual(db.val('SELECT kbps FROM metrics_1m WHERE at=?', (t - day) // 60 * 60), 1)       # 5 秒的數據先併成 1 分鐘的
        self.assertEqual(db.val('SELECT count(*) FROM events WHERE at<?', t - 90 * day), 0)
        self.assertEqual(db.val('SELECT count(*) FROM lives'), 3)
        self.assertEqual(core.val("SELECT count(*) FROM audit_log WHERE action='old'"), 0)

    async def test_files_stop_growing_during_a_long_show(self):
        """一直播一整天。SQLite 的寫入紀錄（-wal）長到約 4 MB 就從頭用，資料本身一天不到 1 MB。"""
        f = await self.user()
        Phone(self, f)
        await self.seconds(8)
        live = self.engine.live(self.engine.channel(f.uid))
        for n in range(86400 // 5):
            self.clock += 5
            live.rx += 3_000_000
            self.engine.chart()
            if n % 12 == 0:
                self.engine.save()
        size = {p.name: p.stat().st_size / 1e6 for p in self.conf.db.iterdir()}
        self.assertTrue(3.5 < size[f'user-{f.uid}.db-wal'] < 4.5 and size['core.db-wal'] < 4.5, size)
        self.assertTrue(size[f'user-{f.uid}.db'] < 1 and size['core.db'] < 1, size)

    async def test_unused_code_stops_after_ninety_days(self):
        f = await self.user()
        self.assertFalse(keeper.sweep(self.store))
        self.clock += 89 * 86400
        self.assertFalse(keeper.sweep(self.store))
        self.clock += 2 * 86400
        self.assertTrue(keeper.sweep(self.store))
        self.assertIsNotNone(self.store.core.val('SELECT revoked_at FROM keys WHERE name=?', f.device))

    async def test_used_code_is_kept(self):
        f = await self.user()
        self.clock += 80 * 86400
        Phone(self, f)
        await self.seconds(3)
        self.clock += 20 * 86400
        self.assertFalse(keeper.sweep(self.store))

    async def test_computer_in_use_is_kept_as_one(self):
        f = await self.user()
        name = (await f.post('/api/me/obs', label='電腦'))[1]['name']
        left = lambda: self.store.core.val('SELECT count(*) FROM keys WHERE revoked_at IS NULL AND ? IN (name,bundle)', name)  # noqa: E731
        self.api.list = [Conn('srt', 'r1', 'read', f'live/{f.code}', name, False, 0, 1000)]          # OBS 一直在拉畫面，控制頁和浮層沒開過
        for _ in range(4):
            self.clock += 40 * 86400
            await self.engine.sample()
            self.engine.save()
            keeper.sweep(self.store)
        self.assertEqual(left(), 3)
        self.assertEqual(self.store.core.val('SELECT used_at FROM keys WHERE name=?', name), int(self.clock))
        self.api.list = []
        self.clock += 91 * 86400
        self.assertTrue(keeper.sweep(self.store))
        self.assertEqual(left(), 0)

    async def test_page_that_stays_open_is_in_use(self):
        f = await self.user()
        code = (await f.post('/api/me/overlay', label='浮層'))[1]
        ws = await self.door('/ws/o', code['url'].split('#')[1])
        await ws.receive_json(timeout=5)
        self.clock += 91 * 86400
        await self.until(lambda: self.store.core.val('SELECT used_at FROM keys WHERE name=?', code['name']) == int(self.clock))

    def test_log_is_kept_at_most_a_day(self):
        log = self.root / 'x.log'
        old = self.root / 'x.log.1'
        mark = self.root / 'x.log.at'
        with open(log, 'ab', buffering=0) as writer:                     # 像 MediaMTX 一樣一直開著
            writer.write(b'first\n')
            keeper.trim_log(log)
            self.assertEqual(log.read_bytes(), b'first\n')
            os.utime(mark, (time.time() - 43201,) * 2)
            keeper.trim_log(log)
            self.assertEqual((log.read_bytes(), old.read_bytes()), (b'', b'first\n'))
            writer.write(b'second\n')
            keeper.trim_log(log)
            self.assertEqual(log.read_bytes(), b'second\n')
            os.utime(mark, (time.time() - 43201,) * 2)
            keeper.trim_log(log)
            self.assertEqual((log.read_bytes(), old.read_bytes()), (b'', b'second\n'))
            os.utime(mark, (time.time() - 43201,) * 2)
            keeper.trim_log(log)
            self.assertEqual((log.read_bytes(), old.read_bytes()), (b'', b''))              # 這 12 小時沒有新的：舊的也要清掉

    def test_log_is_moved_early_when_it_grows_fast(self):
        """有人一直亂連：log 的空間只有 16 MB，滿了就什麼都記不下來。"""
        log, flood = self.root / 'x.log', b'x' * (3 << 20)
        with open(log, 'ab', buffering=0) as writer:
            keeper.trim_log(log)
            writer.write(flood)
            keeper.trim_log(log)
            self.assertEqual(log.stat().st_size, len(flood))
            writer.write(b'!')
            keeper.trim_log(log)
            self.assertEqual((log.stat().st_size, (self.root / 'x.log.1').stat().st_size), (0, len(flood) + 1))


if __name__ == '__main__':
    unittest.main()

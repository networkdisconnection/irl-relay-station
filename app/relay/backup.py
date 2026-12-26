"""備份和還原。

備份是一個 tar.gz，用 age 以站長的公鑰加密，只有站長的私鑰打得開。passphrase 和平台金鑰在裡面還是用主金鑰加密的，
主金鑰不在備份裡。所以每份備份都記下「用的是哪一把主金鑰」，還原前先核對：不對的話，還原完也解不開。
"""
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tarfile
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone

NAME = re.compile(r'core\.db|user-\d+\.db')
MOST = 512 * 1024 * 1024


def pack(db, key_id):
    """每個資料庫複製出完整的一份，加上清單，打包成 tar.gz。正在使用中也可以。"""
    work, sums, out = db / '.backup', {}, io.BytesIO()
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(mode=0o700)
    try:
        for f in sorted(p for p in db.iterdir() if NAME.fullmatch(p.name)):
            with closing(sqlite3.connect(f, timeout=10)) as con:
                con.execute('VACUUM INTO ?', (str(work / f.name),))
            sums[f.name] = hashlib.sha256((work / f.name).read_bytes()).hexdigest()
        with tarfile.open(fileobj=out, mode='w:gz') as tar:
            head = json.dumps({'made_at': int(time.time()), 'key_id': key_id, 'files': sums}).encode()
            info = tarfile.TarInfo('manifest.json')
            info.size, info.mode = len(head), 0o600
            tar.addfile(info, io.BytesIO(head))
            for name in sums:
                tar.add(work / name, name)
        return out.getvalue()
    finally:
        shutil.rmtree(work, ignore_errors=True)


def make(conf, key_id, keep=14):
    """做一份加密的備份，回傳檔名。這裡只留最近 keep 份，更久以前的由家裡的電腦拉回去保存（tools/pull.sh）。"""
    if not re.fullmatch(r'age1[0-9a-z]{20,}', conf.age_recipient):
        raise SystemExit('還沒設定 AGE_RECIPIENT（age 公鑰），沒有做備份')
    stamp = f'{datetime.now(timezone(timedelta(hours=8))):%Y%m%d-%H%M%S}'
    final = conf.backups / f'irl-relay-{stamp}.tar.gz.age'
    part = conf.backups / f'.{final.name}.part'
    p = subprocess.run(['age', '-r', conf.age_recipient, '-o', str(part)], input=pack(conf.db, key_id), stderr=subprocess.PIPE)
    if p.returncode:
        part.unlink(missing_ok=True)
        raise SystemExit('age 加密失敗：' + p.stderr.decode(errors='replace')[-200:])
    os.chmod(part, 0o640)                         # 主機上的管理帳號讀得到，家裡的電腦才拉得走；內容是加密的
    os.replace(part, final)
    for old in sorted(conf.backups.glob('irl-relay-*.tar.gz.age'))[:-keep]:
        old.unlink()
    with closing(sqlite3.connect(conf.db / 'core.db', timeout=10)) as con, con:
        con.execute("INSERT INTO meta VALUES('backup_at',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (str(int(time.time())),))
    return final.name


def check(conf, key_id, stream, who=''):
    """檢查解密後的備份，沒問題才先放在一旁。這一步不會動到現在的資料。who：只要還原這一位使用者（編號）。"""
    stage = conf.db / '.restore'
    shutil.rmtree(stage, ignore_errors=True)
    data = stream.read(MOST + 1)
    if len(data) > MOST:
        raise SystemExit('備份檔太大，沒有動任何資料')
    if data.startswith(b'age-encryption.org/'):
        raise SystemExit('這份備份還沒解密。先在家裡解開，再從標準輸入送進來：age -d -i <私鑰檔> <備份檔> | ssh <這台> /opt/irl-relay/ctl restore -')
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as tar:
            files = {m.name: tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()}
        manifest = json.loads(files.pop('manifest.json'))
        sums, made_with = dict(manifest['files']), manifest['key_id']
    except (tarfile.TarError, KeyError, TypeError, ValueError, OSError, EOFError):
        raise SystemExit('備份檔壞了，沒有動任何資料') from None
    if made_with != key_id:
        raise SystemExit('這份備份用的是另一把主金鑰，還原了也解不開，所以沒有動任何資料。\n先把當時的主金鑰放回 secrets/dash.key，再試一次。')
    if 'core.db' not in files or not all(NAME.fullmatch(n) for n in files) or sums != {n: hashlib.sha256(d).hexdigest() for n, d in files.items()}:
        raise SystemExit('備份檔的內容跟清單對不起來，沒有動任何資料')
    if who and (f'user-{who}.db' not in files or not (conf.db / f'user-{who}.db').exists()):
        raise SystemExit(f'備份裡或這台沒有 {who} 號使用者，沒有動任何資料')
    stage.mkdir(mode=0o700)
    for name, content in files.items():
        (stage / name).write_bytes(content)
        os.chmod(stage / name, 0o600)
        try:
            with closing(sqlite3.connect(stage / name)) as con:
                good = con.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        except sqlite3.DatabaseError:
            good = False
        if not good:
            shutil.rmtree(stage)
            raise SystemExit(f'備份裡的 {name} 壞了，沒有動任何資料')
    return manifest


def commit(conf, who=''):
    """把檢查過的備份換上去。原本的資料先搬到 .before-restore，不直接刪。服務要先停。

    who：只換這一位使用者的功能設定和紀錄（user-<編號>.db）。帳號、推流碼和其他人都不動。
    """
    stage, old, which = conf.db / '.restore', conf.db / '.before-restore', f'user-{who}.db' if who else ''
    if not (stage / 'core.db').exists():
        raise SystemExit('沒有檢查過的備份')
    shutil.rmtree(old, ignore_errors=True)
    old.mkdir(mode=0o700)
    for f in list(conf.db.iterdir()):
        if f.is_file() and f.name.startswith(which):          # 連同 -wal、-shm
            f.rename(old / f.name)
    for f in list(stage.iterdir()):
        if f.name.startswith(which):
            f.rename(conf.db / f.name)
    shutil.rmtree(stage)

"""python -m relay <指令>。由 Docker 和 ctl 呼叫。"""
import asyncio
import json
import logging
import signal
import sys
import urllib.request

import aiohttp
from aiohttp import web

from . import backup, guard, mail, outside, turnstile
from .accounts import Accounts
from .admin import Access, Admin
from .conf import Conf
from .crypt import Passwords, Vault
from .engine import Engine
from .extras import Extras
from .keeper import Keeper
from .loop import every
from .mtx import Api, Applier
from .store import Store
from .web import PAGES, Files, Proxies, Site

SOCK = '/tmp/relay.sock'


def unlock(conf, store):
    """讀主金鑰，並確認它跟資料庫是一對。不對的話，passphrase 和平台金鑰都解不開。"""
    vault = Vault.load(conf.key)
    if store.get('key_id') is None:
        store.put('key_id', vault.key_id)
    if store.get('key_id') != vault.key_id:
        raise SystemExit('主金鑰跟資料庫對不起來。把原本的主金鑰放回 secrets/dash.key')
    return vault


async def serve(conf):
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    store = Store(conf.db)
    vault = unlock(conf, store)
    api = Api(conf, vault)
    applier = Applier(conf, store, vault, api)
    accounts = Accounts(conf, store, vault, Passwords())
    engine, proxies = Engine(conf, store, api, applier), Proxies()
    extras = Extras(conf, store, vault, accounts, engine)
    shared, access = conf.web / 'shared', Access(conf)
    pages = Files({'/': 'index.html'}, conf.web / 'admin', shared)
    site = Site(conf, store, vault, accounts, engine, extras, proxies, Files(PAGES, conf.web / 'site', shared, host=conf.live_host))
    runners = []
    try:
        for app, listen in (
            (site.app(), lambda r: web.TCPSite(r, port=8000)),
            (Admin(conf, store, accounts, engine, extras, pages, access).app(), lambda r: web.TCPSite(r, port=8001)),
            (Admin(conf, store, accounts, engine, extras, pages, access, trusted=True).app(), lambda r: web.UnixSite(r, SOCK)),
        ):
            runners.append(web.AppRunner(app, access_log=None, shutdown_timeout=2))
            await runners[-1].setup()
            await listen(runners[-1]).start()
        applier.poke()                            # 啟動時，設定檔一律照資料庫重新產生
        async with asyncio.TaskGroup() as g:
            for work in guard.watch(), applier.run(), engine.run(), extras.run(), proxies.run(), Keeper(conf, store, vault, applier).run(), every(60, accounts.report):
                g.create_task(work)
    finally:
        for r in runners:
            await r.cleanup()
        await extras.close()
        await api.close()
        engine.save()
        store.close()


def first(conf):
    """MediaMTX 還沒啟動時，先把資料庫和設定檔準備好。"""
    store = Store(conf.db)
    applier = Applier(conf, store, unlock(conf, store), None)
    applier.write(applier.next_version())
    store.close()


async def call(path, **data):
    async with aiohttp.ClientSession(connector=aiohttp.UnixConnector(SOCK)) as http:
        async with http.post(f'http://relay/api/{path}', json=data) as r:
            return await r.json()


def main():
    logging.basicConfig(level=logging.WARNING, format='%(levelname)s %(name)s：%(message)s')
    what, args, conf = (sys.argv + [''])[1], sys.argv[2:], Conf.load()
    if what == 'serve':
        guard.require()
        try:
            asyncio.run(serve(conf))
        except asyncio.CancelledError:
            pass
    elif what == 'health':
        with urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=5) as r:
            print('網站和 MediaMTX：正常' if json.load(r).get('name') == 'irl' else '不正常')
    elif what == 'outside':
        for good, text in outside.look(conf):
            print('✓' if good else '✗', text)
    elif what == 'turnstile':                     # 從標準輸入讀 Secret Key，問 Cloudflare 能不能用。可以用的話，結束代碼是 0
        raise SystemExit(asyncio.run(turnstile.trouble(conf, sys.stdin.readline().strip())) or 0)
    elif what == 'mail':                          # 從標準輸入讀寄信用的權杖，登入一次，再寄一封測試信給站長。可以用的話，結束代碼是 0
        raise SystemExit(mail.trouble(conf, sys.stdin.readline().strip(), conf.owner) or 0)
    elif what == 'init':
        first(conf)
    elif what == 'backup':
        print(backup.make(conf, Vault.load(conf.key).key_id))
    elif what == 'restore-check':
        backup.check(conf, Vault.load(conf.key).key_id, sys.stdin.buffer, *args)
    elif what == 'restore-commit':
        backup.commit(conf, *args)
        if not args:
            first(conf)
    elif what == 'invite' and args:
        r = asyncio.run(call('invite', nick=args[0]))
        print(r.get('link') or f"沒有建立：{r.get('error')}")
    elif what == 'join' and args in (['on'], ['off']):
        r = asyncio.run(call('join', on=args == ['on']))
        raise SystemExit(f"沒有改：{r['error']}" if 'error' in r else 0)
    else:
        raise SystemExit('用法：python -m relay serve|init|health|outside|turnstile|mail|backup|restore-check [編號]|restore-commit [編號]|invite <暱稱>|join on|off')


if __name__ == '__main__':
    main()

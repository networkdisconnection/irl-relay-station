"""追隨通知：有人按下追隨，直播畫面上就跳出一則。

Twitch 只把「誰追隨了」告訴頻道主同意過的程式，所以每個人要連接一次自己的 Twitch 帳號。用的是裝置授權：這裡拿到一組代碼，
使用者在任何一台打得開 twitch.tv 的裝置上按同意就好，帳號和密碼都不會經過這裡。只要求看得到誰追隨，不能改任何東西。
這個程式在 Twitch 登記成公開的用戶端，只有 Client ID，沒有密鑰。

access token 只留在記憶體，大約 4 小時換一次。refresh token 用主金鑰加密，放在那個人自己的資料庫；它用一次就換新的，
30 天沒用會失效，所以就算沒有直播，也每 7 天換一次。
"""
import asyncio
import logging
import time
from collections import deque

import aiohttp

from .errors import Refused
from .loop import where
from .store import now

log = logging.getLogger('twitch')
mono = time.monotonic
SCOPE = 'moderator:read:followers'
DEVICE = 'urn:ietf:params:oauth:grant-type:device_code'
PAGE = 'https://www.twitch.tv/'
WEEK = 7 * 86400
HOUR = 3600


class Gone(Exception):
    """授權沒有了：使用者在 Twitch 取消了、改了密碼，或是太久沒用。要請對方再連接一次。"""


class Twitch:
    IDLE = 600                       # 沒人看、也沒在播，這麼久之後就離開
    PACE = 5                         # 等使用者按同意時，幾秒問一次。Twitch 也會說，取比較久的
    SLACK = 10                       # 說好多久會有消息，再多等幾秒還沒有，就當作斷線
    STEADY = 60                      # 至少聽了這麼久才斷的，不是連不上，馬上就可以再連

    def __init__(self, conf, store, vault, engine, chat):
        self.conf, self.store, self.vault, self.engine, self.chat, self._http = conf, store, vault, engine, chat, None
        self._asking, self._access, self._watching, self._idle, self._seen, self._locks, self._busy = {}, {}, {}, {}, {}, {}, set()

    async def close(self):
        for uid in [*self._asking, *self._watching]:
            self._leave(uid)
        if self._http:
            await self._http.close()

    def _leave(self, uid):
        """不再等使用者同意，也不再聽。"""
        asking, watching = self._asking.pop(uid, None), self._watching.pop(uid, None)
        for task in filter(None, (asking and asking['task'], watching)):
            if task is not asyncio.current_task():
                task.cancel()

    def forget(self, uid):
        """帳號停用或刪除。"""
        self._leave(uid)
        for d in self._access, self._idle, self._seen, self._locks:
            d.pop(uid, None)

    def state(self, uid):
        """給前端的，沒有任何權杖。None＝這台還沒有設定 Client ID，用不了。"""
        if not self.conf.twitch_id:
            return None
        asking, saved = self._asking.get(uid), self._saved(uid)
        if asking:
            return {'state': 'asking', 'url': asking['url'], 'code': asking['code']}
        return {'state': 'off' if not saved else 'on' if saved['token'] else 'again', 'login': saved and saved['login']}

    def _saved(self, uid):
        return self.store.setting(uid, 'follow')

    # ── 跟 Twitch 說話 ──

    def _client(self):
        if self._http is None:
            self._http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
        return self._http

    async def _post(self, path, **form):
        """回傳 (狀態碼, 內容)。內容裡有權杖，不能寫進 log。"""
        async with self._client().post(f'{self.conf.twitch_login}/{path}', data={'client_id': self.conf.twitch_id, **form}) as r:
            try:
                data = await r.json(content_type=None)
            except ValueError:
                data = None
            return r.status, data if isinstance(data, dict) else {}

    async def _who(self, access):
        """這把 access token 是誰的、能做什麼。不能用了就是 None。"""
        async with self._client().get(f'{self.conf.twitch_login}/validate', headers={'Authorization': f'OAuth {access}'}) as r:
            if r.status == 401:
                return None
            r.raise_for_status()
            return await r.json(content_type=None)

    # ── 連接和取消 ──

    async def ask(self, uid):
        """拿一組代碼，請使用者到 twitch.tv 按同意。"""
        if not self.conf.twitch_id:
            raise Refused('notwitch', 503)
        try:
            status, d = await self._post('device', scopes=SCOPE)
        except (aiohttp.ClientError, TimeoutError):
            status, d = 0, {}
        url = str(d.get('verification_uri', ''))
        if status != 200 or not url.startswith(PAGE):
            log.error('拿不到 Twitch 的代碼（%s）。400 的話，多半是 TWITCH_CLIENT_ID 不對', status)
            raise Refused('notwitch', 503)
        self._leave(uid)
        wait, until = max(self.PACE, d.get('interval') or 0), mono() + min(d.get('expires_in') or 1800, 1800)
        self._asking[uid] = {'url': url, 'code': str(d['user_code']), 'task': asyncio.ensure_future(self._wait(uid, d['device_code'], wait, until))}

    async def _wait(self, uid, device, wait, until):
        try:
            while mono() < until:
                await asyncio.sleep(wait)
                try:
                    status, d = await self._post('token', scopes=SCOPE, device_code=device, grant_type=DEVICE)
                    if status == 200:
                        await self._agreed(uid, d)
                        break
                    if status == 400 and d.get('message') != 'authorization_pending':
                        break                         # 對方按了取消，或是代碼過期了
                except (aiohttp.ClientError, TimeoutError):
                    pass                              # 網路斷一下，下一輪再問
        except Exception as e:
            log.error('連接 Twitch 失敗：%s', where(e))
        finally:
            if self._asking.get(uid, {}).get('task') is asyncio.current_task():
                del self._asking[uid]

    async def _agreed(self, uid, d):
        who = await self._who(d['access_token'])
        if not who or who.get('client_id') != self.conf.twitch_id or SCOPE not in (who.get('scopes') or ()):
            raise ValueError
        self._keep(uid, str(who['login']), str(who['user_id']), d)
        if not self.store.setting(uid, 'twitch'):     # 聊天室要讀哪個頻道，還沒填的話順便填好
            self.store.keep(uid, 'twitch', str(who['login']))
        self.engine.note(uid, 'follow')

    def _keep(self, uid, login, twitch, d):
        """先存好再用：舊的 refresh token 這時候已經作廢了。"""
        self.store.keep(uid, 'follow', {'login': login, 'id': twitch, 'token': self.vault.seal(d['refresh_token'], f'{uid}:follow'), 'at': now()})
        self._access[uid] = d['access_token'], mono() + max(60, min(d.get('expires_in') or 0, 4 * HOUR) - 300)

    async def stop(self, uid):
        """取消連接：請 Twitch 把權杖作廢，這裡也刪掉。"""
        self._leave(uid)
        have = self._access.pop(uid, None)
        self.store.user(uid).run("DELETE FROM settings WHERE k='follow'")
        if have:
            try:
                await self._post('revoke', token=have[0])
            except (aiohttp.ClientError, TimeoutError):
                pass                                  # 這裡已經刪掉了，沒有人能再用

    # ── 權杖 ──

    async def _token(self, uid, bad=None):
        """一把能用的 access token。快到期，或 Twitch 說 bad 這一把不能用了，就換一把。"""
        task = asyncio.ensure_future(self._exchange(uid, bad))       # 換到一半不能被取消：舊的用過了，新的還沒存，就再也接不回來
        self._busy.add(task)
        task.add_done_callback(self._busy.discard)
        return await asyncio.shield(task)

    async def _exchange(self, uid, bad):
        async with self._locks.setdefault(uid, asyncio.Lock()):       # refresh token 只能用一次，不能兩邊同時換
            have, saved = self._access.get(uid), self._saved(uid)
            if not saved or not saved['token']:
                raise Gone
            if have and mono() < have[1] and have[0] != bad:
                return have[0]
            status, d = await self._post('token', grant_type='refresh_token', refresh_token=self.vault.open(saved['token'], f'{uid}:follow'))
            if status in (400, 401):
                self._lost(uid)
            if status != 200:
                raise ConnectionError
            self._keep(uid, saved['login'], saved['id'], d)
            return d['access_token']

    def _lost(self, uid):
        """授權沒有了。記下來，畫面上才會請對方再連接一次。"""
        self._access.pop(uid, None)
        saved = self._saved(uid)
        if saved:
            self.store.keep(uid, 'follow', {**saved, 'token': None})
        raise Gone

    async def renew(self):
        """每小時看一次：7 天沒換過的，就換一次，不讓它放到失效。"""
        for ch in self.engine.channels() if self.conf.twitch_id else ():
            uid, saved = ch['user_id'], self._saved(ch['user_id'])
            if saved and saved['token'] and now() - saved['at'] > WEEK:
                try:
                    self._access.pop(uid, None)
                    await self._token(uid)
                except Gone:
                    log.info('Twitch 的授權沒有了，等使用者再連接一次')
                except (aiohttp.ClientError, TimeoutError, ConnectionError):
                    pass                              # 還有三個星期可以試

    # ── 聽有沒有人追隨 ──

    def tick(self):
        """每 5 秒看一次誰需要。跟聊天室一樣：在播，或有人開著網頁。"""
        for ch in self.engine.channels() if self.conf.twitch_id else ():
            uid, saved = ch['user_id'], self._saved(ch['user_id'])
            wanted = bool(saved and saved['token']) and (self.engine.listeners.get(uid) or ch['air'] == 'on')
            self._idle[uid] = 0 if wanted else self._idle.get(uid, 0) + 5
            if wanted and uid not in self._watching:
                self._watching[uid] = asyncio.ensure_future(self._watch(uid))
            elif uid in self._watching and self._idle[uid] >= self.IDLE:
                self._watching.pop(uid).cancel()

    async def _watch(self, uid):
        """斷了就重連。一直連不上的話，越等越久。授權沒有了就停。"""
        wait = 5
        while True:
            began = mono()
            try:
                await self._listen(uid)               # 不會自己回來，斷線的時候會丟出錯誤
            except Gone:
                log.info('Twitch 的授權沒有了，等使用者再連接一次')
                self._watching.pop(uid, None)
                return
            except Exception as e:                    # 不管出什麼錯都要再連，不然以後都沒有通知
                log.info('聽追隨的連線斷了：%s', where(e))
            if mono() - began >= self.STEADY:
                wait = 5
            await asyncio.sleep(wait)
            wait = min(wait * 2, 300)

    async def _listen(self, uid):
        """連上 EventSub，一直聽到斷線為止。這條連線不能送任何東西過去，不然 Twitch 會把它關掉。"""
        access, keep, checked = await self._token(uid), 30, mono()
        ws = await self._client().ws_connect(f'{self.conf.twitch_events}?keepalive_timeout_seconds={keep}', max_msg_size=64 * 1024)
        try:
            session = (await self._next(ws, keep))['payload']['session']
            keep = session.get('keepalive_timeout_seconds') or keep
            access = await self._subscribe(uid, access, session['id'])
            while True:
                m = await self._next(ws, keep)
                kind, payload = m['metadata']['message_type'], m.get('payload') or {}
                if kind == 'notification' and payload['subscription']['type'] == 'channel.follow':
                    self._followed(uid, payload['event'])
                elif kind == 'session_reconnect':     # Twitch 要換機器：接上新的，它說好了，才關舊的。訂閱會跟著過去
                    new = await self._client().ws_connect(payload['session']['reconnect_url'], max_msg_size=64 * 1024)
                    old, ws = ws, new
                    try:
                        await self._next(ws, keep)
                    finally:
                        await old.close()
                elif kind == 'revocation':
                    self._lost(uid)
                if mono() - checked >= HOUR:          # Twitch 規定每小時要確認一次授權還在
                    checked, access = mono(), await self._token(uid)
                    if not await self._who(access):
                        access = await self._token(uid, access)
        finally:
            await ws.close()

    async def _next(self, ws, keep):
        m = await ws.receive(timeout=keep + self.SLACK)
        if m.type != aiohttp.WSMsgType.TEXT:
            raise ConnectionError
        return m.json()

    async def _subscribe(self, uid, access, session):
        """請 Twitch 有人追隨時說一聲。要在連上之後 10 秒內做。回傳能用的 access token。"""
        me = self._saved(uid)['id']
        want = {'type': 'channel.follow', 'version': '2', 'condition': {'broadcaster_user_id': me, 'moderator_user_id': me},
                'transport': {'method': 'websocket', 'session_id': session}}
        for again in False, True:
            async with self._client().post(f'{self.conf.twitch_api}/eventsub/subscriptions', json=want,
                                           headers={'Authorization': f'Bearer {access}', 'Client-Id': self.conf.twitch_id}) as r:
                if r.status in (202, 409):            # 409：已經有了
                    return access
                if r.status == 403:                   # 權限不夠
                    self._lost(uid)
                if r.status != 401 or again:
                    log.info('Twitch 不讓我們聽追隨：%s', r.status)
                    raise ConnectionError
            access = await self._token(uid, access)

    def _followed(self, uid, event):
        """同一個人只說一次：有人會取消再追隨，一直洗。"""
        seen, who = self._seen.setdefault(uid, deque(maxlen=1000)), str(event['user_id'])
        if who not in seen:
            seen.append(who)
            self.chat.followed(uid, ''.join(c for c in str(event['user_name']) if c.isprintable())[:40])

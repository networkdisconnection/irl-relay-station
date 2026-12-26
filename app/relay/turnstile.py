"""登入和註冊之前，先用 Cloudflare Turnstile 確認來的是人，不是程式。

登入和忘記密碼時沒有通過也可以，但全部加起來一小時最多 SPARE 次。有些地方很難連到這個驗證，開著 VPN 也可能一直過不了，
而使用者常常就是這種情況，不能把他們關在外面。這麼少的次數，也不夠用來猜密碼。
註冊就一定要通過：沒有別的東西擋得住程式一直註冊。真的過不了的人，可以請站長給邀請連結。
"""
import logging
import time
from collections import deque

import aiohttp

from .errors import Refused
from .loop import where

log = logging.getLogger('turnstile')
CLOUDFLARE = 'https://challenges.cloudflare.com'      # 網頁上的程式和框架也都從這裡來
PROBE = 'XXXX.DUMMY.TOKEN.XXXX'                       # 假的權杖：Cloudflare 說權杖不對，就表示 Secret Key 是對的


class Turnstile:
    SPARE, HOUR, BUSY = 20, 3600, 8

    def __init__(self, conf, clock=time.monotonic):
        self.conf, self._clock, self._asking, self._spared = conf, clock, 0, deque()
        self._hosts = {o.removeprefix('https://').split(':')[0] for o in conf.origins()}

    def _secret(self):
        try:
            return self.conf.turnstile_key.read_text().strip()
        except OSError:
            return ''

    def asks(self):
        """要放驗證的話，給網頁 site key。少了 Secret Key 就沒辦法檢查，所以也不放。"""
        return {'human': self.conf.turnstile} if self.conf.turnstile and self._secret() else {}

    async def check(self, token, action):
        """登入和忘記密碼用的。通過，或沒有啟用，回傳 True。沒有通過但還有名額，回傳 False。名額用完就擋下來。"""
        why = await self._refused(token, action) if self.asks() else ''
        if not why:
            return True
        t = self._clock()
        while self._spared and t - self._spared[0] > self.HOUR:
            self._spared.popleft()
        if len(self._spared) >= self.SPARE:       # 不寫紀錄：有人一直來試的話，會把別的紀錄擠掉
            raise Refused('human', 403)
        self._spared.append(t)
        log.warning('有人登入或忘記密碼時沒有通過 Cloudflare 的驗證（%s）。還是讓對方試，這一小時還剩 %d 次', why, self.SPARE - len(self._spared))
        return False

    async def must(self, token):
        """註冊用的：沒有通過，或沒有啟用，都不行。"""
        if not self.asks() or await self._refused(token, 'join'):
            raise Refused('robot', 403)

    async def _refused(self, token, action):
        """空字串＝通過了，不然就是原因。原因裡不能有權杖和 Secret Key。

        action：權杖要是在哪一頁拿到的（login 登入、join 註冊、forgot 忘記密碼），跟網頁（enter.js）說好的。別的地方拿到的不能用。
        """
        if not isinstance(token, str) or not 0 < len(token) <= 2048:
            return '沒有權杖'
        if self._asking >= self.BUSY:
            return '同時有太多人在登入'
        self._asking += 1
        try:
            d = await ask(self.conf.turnstile_url, self._secret(), token)
        except Exception as e:
            return f'問不到 Cloudflare：{where(e)}'
        finally:
            self._asking -= 1
        if d.get('success') is not True:
            return codes(d) or '沒有說原因'
        if d.get('action') != action or d.get('hostname') not in self._hosts:
            return '這個權杖不是在這一頁拿到的'
        return ''


async def ask(url, secret, token):
    """Cloudflare 的回答。不送使用者的 IP：開關 VPN 會換 IP，送了反而容易誤判。"""
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as http:
        async with http.post(url, data={'secret': secret, 'response': token}) as r:
            d = await r.json(content_type=None)
            if not isinstance(d, dict):
                raise ValueError
            return d


def codes(d):
    found = d.get('error-codes')
    return '、'.join(str(c)[:60] for c in found[:5]) if isinstance(found, list) else ''


async def trouble(conf, secret):
    """這把 Secret Key 哪裡不對，空字串＝可以用。它跟 site key 是不是同一組，要真的登入一次才知道。"""
    try:
        d = await ask(conf.turnstile_url, secret, PROBE)
    except Exception as e:
        return f'問不到 Cloudflare，請過一會再試一次：{where(e)}'
    return '' if d.get('success') is True or codes(d) == 'invalid-input-response' else 'Cloudflare 不認得這個 Secret Key'

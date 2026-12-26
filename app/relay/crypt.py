"""亂數碼、雜湊、主金鑰加密、登入密碼。"""
import asyncio
import base64
import hashlib
import hmac
import secrets
import string

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .errors import Refused

ALNUM = string.ascii_lowercase + string.digits


def token(n=32):
    """只用英數字，放進網址和設定檔都不用跳脫。32 個字大約 165 位元。"""
    return ''.join(secrets.choice(ALNUM) for _ in range(n))


def digest(text):
    """各種碼都是亂數，不是人想的密碼，存 SHA-256 就夠。"""
    return hashlib.sha256(text.encode()).hexdigest()


def mtx_hash(hexdigest):
    """MediaMTX 設定檔吃的格式。"""
    return 'sha256:' + base64.b64encode(bytes.fromhex(hexdigest)).decode()


class Vault:
    """主金鑰。passphrase 和平台金鑰用它加密後才存進資料庫；金鑰本身不在資料庫，也不在備份。"""

    def __init__(self, key):
        if len(key) != 32:
            raise ValueError('主金鑰的長度不對')
        self._key, self._aes = key, AESGCM(key)

    @classmethod
    def load(cls, path):
        return cls(base64.b64decode(path.read_text().strip(), validate=True))

    def derive(self, label):
        """內部帳號的密碼：由主金鑰算出來，不用另外存。"""
        return hmac.new(self._key, label.encode(), hashlib.sha256).hexdigest()

    @property
    def key_id(self):
        """認得出是哪一把，但推不回去。寫在備份裡，還原時先核對。"""
        return self.derive('key id')[:16]

    def seal(self, text, what):
        """what 是這份密文的位置。搬到別人的欄位就解不開。"""
        nonce = secrets.token_bytes(12)
        return base64.b64encode(nonce + self._aes.encrypt(nonce, text.encode(), what.encode())).decode()

    def open(self, sealed, what):
        raw = base64.b64decode(sealed)
        try:
            return self._aes.decrypt(raw[:12], raw[12:], what.encode()).decode()
        except InvalidTag:
            raise ValueError(f'解不開：{what}（主金鑰不對，或資料壞了）') from None


class Passwords:
    """人的登入密碼用 Argon2id。一次最多算兩個，記憶體才不會爆；最多 10 個在排隊，有人亂灌時 CPU 才不會一直被占著。"""

    def __init__(self):
        self._hasher = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)
        self._gate, self._waiting = asyncio.Semaphore(2), 0
        self._nobody = self._hasher.hash(token())

    async def _work(self, fn, *args):
        if self._waiting >= 12:
            raise Refused('wait', 429, seconds=10)
        self._waiting += 1
        try:
            async with self._gate:
                return await asyncio.to_thread(fn, *args)
        finally:
            self._waiting -= 1

    async def hash(self, password):
        return await self._work(self._hasher.hash, password)

    async def check(self, stored, password):
        """帳號不存在時也照樣算一次，回應的時間才看不出差別。"""
        ok = await self._work(self._try, stored or self._nobody, password)
        return ok and stored is not None

    def _try(self, stored, password):
        try:
            return self._hasher.verify(stored, password)
        except (Argon2Error, InvalidHashError):
            return False

"""寄信：註冊和忘記密碼的驗證碼、申請的結果、告訴站長有新的申請。

用 .env 寫的那個信箱寄（Proton Mail，或其他支援 STARTTLS 的），權杖用 ctl mail 放進來。沒有設定好，就不能開放註冊。
寄不出去的時候，只記錄錯誤的種類和伺服器的代碼：收件人、驗證碼和信的內容都不寫。
"""
import asyncio
import html
import logging
import re
import secrets
import smtplib
import ssl
import time
from collections import deque
from contextlib import suppress
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from weakref import WeakValueDictionary

from .errors import Refused
from .store import now

log = logging.getLogger('mail')
# 跟瀏覽器的 <input type="email"> 同一套規則，另外要求網域至少有一個點
ADDRESS = re.compile(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+")
DAY = 86400
BRAND = {'tw': 'IRL 中繼站', 'cn': 'IRL 中转站'}


def address(text):
    """整理成存起來的樣子：沒有空白，一律小寫。看起來不是 Email 就不收。"""
    text = str(text).strip().lower()
    if len(text) > 254 or not ADDRESS.fullmatch(text):
        raise Refused('email')
    return text


# ── 信的內容 ──

# 每封信：主旨和一段一段的內文。只有一個 {…} 的那一段會變成大字（驗證碼、帳號）或按鈕（連結）
LETTERS = {
    'tw': {
        'join': ('驗證碼 {code}', ['有人用這個 Email 在「IRL 中繼站」註冊帳號。如果是你，請回到註冊的頁面，輸入這組驗證碼：', '{code}', '驗證碼在 15 分鐘內有效。', '如果不是你，請不用理會這封信。沒有輸入驗證碼，就不會建立帳號。']),
        'have': ('你已經有帳號了', ['剛才有人在「IRL 中繼站」填了這個 Email，不過它已經有帳號了：', '{login}', '請直接登入。如果忘記密碼，可以在這裡重新設定：', '{link}', '如果剛才不是你，請不用理會這封信，你的帳號沒有任何改變。']),
        'off': ('這個 Email 的帳號已經停用', ['剛才有人在「IRL 中繼站」填了這個 Email。它的帳號已經停用，所以不能再註冊，也不能重新設定密碼。', '如果你想繼續使用，請直接回覆這封信。']),
        'forgot': ('驗證碼 {code}', ['有人想重新設定「IRL 中繼站」帳號「{login}」的密碼。如果是你，請回到剛才的頁面，輸入這組驗證碼：', '{code}', '驗證碼在 15 分鐘內有效，請不要告訴別人。', '如果不是你，請不用理會這封信，你的密碼不會改變。']),
        # 還不知道是不是本人的信箱，所以不寫帳號：名稱是別人自己取的，可能拿來寄廣告
        'email': ('驗證碼 {code}', ['有人想把「IRL 中繼站」帳號的 Email 設定成這個信箱。如果是你，請回到剛才的頁面，輸入這組驗證碼：', '{code}', '驗證碼在 15 分鐘內有效。', '如果不是你，請不用理會這封信。']),
        'moved': ('你的 Email 已經更改', ['「IRL 中繼站」的帳號「{login}」已經改用另一個 Email，之後的信不會再寄到這裡。', '如果不是你改的，請馬上回覆這封信。']),
        'yes': ('你可以開始直播了', ['「IRL 中繼站」的管理員已經允許你的帳號直播。', '請用帳號「{login}」登入。第一次使用的話，請到「懶人包」依照步驟設定手機，完成試播之後就能開始直播。', '{link}']),
        'no': ('你的申請沒有通過', ['「IRL 中繼站」的管理員看過了帳號「{login}」的申請，這次沒有同意。', '{reason}', '你可以登入網站，修改申請的內容之後再送出一次。', '{link}']),
        'stop': ('你的直播已經暫停', ['「IRL 中繼站」的管理員暫停了帳號「{login}」的直播。', '{reason}', '你還是可以登入，帳號和設定也都會保留，只是暫時不能直播。恢復的時候，我們會再寄信通知你。', '{link}']),
        'asked': ('有 {n} 件申請等你審核', ['有人在「IRL 中繼站」申請直播：{names}', '請到管理頁查看申請的內容，再決定要不要同意。', '{link}']),
        'test': ('測試信', ['看到這封信，就表示中繼站可以寄信了。', '接下來可以到管理頁開放註冊。', '{link}']),
        'notice': ('申請的通知會寄到這裡', ['之後有人申請直播，中繼站就會寄信到這個信箱。', '每次只會寄一封。如果你收到兩封一樣的，另一封是信箱的轉寄規則送來的。', '{link}']),
        'foot': '這封信由系統寄出。如果有問題，直接回覆就可以。',
        'open': {'have': '重新設定密碼', 'yes': '前往 IRL 中繼站', 'no': '前往 IRL 中繼站', 'stop': '前往 IRL 中繼站', 'asked': '開啟管理頁', 'test': '開啟管理頁', 'notice': '開啟管理頁'}, 'why': '管理員的說明：{reason}'},
    'cn': {
        'join': ('验证码 {code}', ['有人用这个邮箱在“IRL 中转站”注册账号。如果是你，请回到注册的页面，输入这组验证码：', '{code}', '验证码在 15 分钟内有效。', '如果不是你，请忽略这封邮件。没有输入验证码，就不会创建账号。']),
        'have': ('你已经有账号了', ['刚才有人在“IRL 中转站”填写了这个邮箱，不过它已经有账号了：', '{login}', '请直接登录。如果忘记密码，可以在这里重新设置：', '{link}', '如果刚才不是你，请忽略这封邮件，你的账号没有任何改变。']),
        'off': ('这个邮箱的账号已经停用', ['刚才有人在“IRL 中转站”填写了这个邮箱。它的账号已经停用，所以不能再注册，也不能重新设置密码。', '如果你想继续使用，请直接回复这封邮件。']),
        'forgot': ('验证码 {code}', ['有人想重新设置“IRL 中转站”账号“{login}”的密码。如果是你，请回到刚才的页面，输入这组验证码：', '{code}', '验证码在 15 分钟内有效，请不要告诉别人。', '如果不是你，请忽略这封邮件，你的密码不会改变。']),
        'email': ('验证码 {code}', ['有人想把“IRL 中转站”账号的邮箱设置成这一个。如果是你，请回到刚才的页面，输入这组验证码：', '{code}', '验证码在 15 分钟内有效。', '如果不是你，请忽略这封邮件。']),
        'moved': ('你的邮箱已经更改', ['“IRL 中转站”的账号“{login}”已经改用另一个邮箱，之后的邮件不会再发到这里。', '如果不是你改的，请马上回复这封邮件。']),
        'yes': ('你可以开始直播了', ['“IRL 中转站”的管理员已经允许你的账号直播。', '请用账号“{login}”登录。第一次使用的话，请到“懒人包”按照步骤设置手机，完成试播之后就能开始直播。', '{link}']),
        'stop': ('你的直播已经暂停', ['“IRL 中转站”的管理员暂停了账号“{login}”的直播。', '{reason}', '你还是可以登录，账号和设置也都会保留，只是暂时不能直播。恢复的时候，我们会再发邮件通知你。', '{link}']),
        'no': ('你的申请没有通过', ['“IRL 中转站”的管理员看过了账号“{login}”的申请，这次没有同意。', '{reason}', '你可以登录网站，修改申请的内容之后再提交一次。', '{link}']),
        'foot': '这封邮件由系统发出。如果有问题，直接回复就可以。',
        'open': {'have': '重新设置密码', 'yes': '前往 IRL 中转站', 'no': '前往 IRL 中转站', 'stop': '前往 IRL 中转站'}, 'why': '管理员的说明：{reason}'}}
BIG = 'margin:0 0 16px;font-size:28px;font-weight:700;font-family:Menlo,Consolas,monospace'
BUTTON = 'display:inline-block;padding:10px 20px;border-radius:8px;background:#1f5fd6;color:#ffffff;text-decoration:none;font-weight:700'


def letter(lang, what, **v):
    """(寄件人的名稱, 主旨, 純文字, HTML)。別人填的字（帳號、原因）放進 HTML 之前要先轉過。"""
    words = LETTERS[lang]
    title, parts = words[what]
    plain, rich = [], []
    for part in parts:
        if part == '{link}':
            plain.append(v['link'])
            rich.append(f'<p style="margin:0 0 16px"><a href="{html.escape(v["link"])}" style="{BUTTON}">{words["open"][what]}</a></p>')
        elif part == '{reason}':
            if v.get('reason'):
                plain.append(words['why'].format(**v))
                rich.append(f'<p style="margin:0 0 16px">{html.escape(plain[-1])}</p>')
        else:
            text = part.format(**v)
            plain.append(text)
            rich.append(f'<p style="{BIG if part in ("{code}", "{login}") else "margin:0 0 16px"}">{html.escape(text)}</p>')
    page = (f'<!DOCTYPE html><html lang="{"zh-Hans" if lang == "cn" else "zh-Hant-TW"}"><meta charset="utf-8"><meta name="color-scheme" content="light dark">'
            f'<body style="margin:0;padding:24px;font:16px/1.7 -apple-system,\'Segoe UI\',\'PingFang TC\',\'Microsoft JhengHei\',sans-serif"><div style="max-width:480px;margin:0 auto">'
            f'<p style="margin:0 0 24px;font-weight:700">{BRAND[lang]}</p>{"".join(rich)}<p style="margin:24px 0 0;font-size:13px;opacity:.7">{words["foot"]}</p></div></body></html>')
    return BRAND[lang], f'{BRAND[lang]}：{title.format(**v)}', '\n\n'.join([*plain, f'—\n{words["foot"]}']) + '\n', page


# ── 寄出去 ──

def tls():
    """認得憑證才寄。憑證不對的話，權杖會送給假的伺服器。"""
    return ssl.create_default_context()


def post(conf, secret, to=None, letter=None):
    """連到寄信的伺服器並登入，有給信的話就寄出去。要在另一個執行緒裡跑，因為會等網路。"""
    s = smtplib.SMTP(conf.mail_host, conf.mail_port, local_hostname=conf.live_host, timeout=10)
    try:
        s.starttls(context=tls())
        s.login(conf.mail_from, secret)
        if letter:
            brand, title, plain, rich = letter
            m = EmailMessage()
            m['From'], m['To'], m['Subject'] = formataddr((brand, conf.mail_from)), to, title
            if conf.mail_reply:
                m['Reply-To'] = conf.mail_reply
            m['Date'], m['Message-ID'], m['Auto-Submitted'] = formatdate(), make_msgid(domain=conf.mail_from.partition('@')[2]), 'auto-generated'
            m.set_content(plain)
            m.add_alternative(rich, subtype='html')
            s.send_message(m)
    finally:
        with suppress(OSError):                   # 伺服器收下之後，道別時才斷線的話，信已經寄出去了。當成沒寄到，就會再寄一封一樣的
            s.quit()
        s.close()


def why(e):
    """錯誤的種類和伺服器回的代碼。伺服器寫的那一段可能有收件人，所以不留。"""
    code = getattr(e, 'smtp_code', None) or next((c for c, _ in getattr(e, 'recipients', {}).values()), '')
    return f'{type(e).__name__} {code}'.strip()


def trouble(conf, secret, to=None):
    """這個權杖哪裡不對，空字串＝可以用。有給 to 的話，順便寄一封測試信過去。"""
    try:
        post(conf, secret, to, letter('tw', 'test', link=f'https://{conf.admin_host}/') if to else None)
    except smtplib.SMTPAuthenticationError:
        return f'寄信的伺服器不接受這個權杖。請確認它是幫 {conf.mail_from} 產生的'
    except smtplib.SMTPException as e:
        return f'寄信的伺服器不肯寄：{why(e)}'
    except OSError as e:
        return f'連不到寄信的伺服器 {conf.mail_host}:{conf.mail_port}，請過一會再試一次：{why(e)}'
    return ''


class Mail:
    def __init__(self, conf):
        self.conf, self.bad = conf, None          # bad：上一封沒有寄出去的話，是什麼時候、為什麼。寄出去就清掉
        self._line, self._each, self._going = asyncio.Semaphore(2), WeakValueDictionary(), set()      # 最多同時寄兩封；每個人自己的隊伍；背景正在寄的

    def _secret(self):
        try:
            return self.conf.mail_key.read_text().strip()
        except OSError:
            return ''

    @property
    def ready(self):
        return bool(self.conf.mail_host and self.conf.mail_from and self._secret())

    async def send(self, to, lang, what, **v):
        """寄一封信，寄出去了才回來。"""
        if not self.ready:
            raise Refused('mail', 503)
        one = self._each.setdefault(to, asyncio.Lock())             # 同一個人的信照順序寄。剛暫停又恢復的話，兩封同時寄，最後收到的可能是「暫停」
        async with one, self._line:
            try:
                await asyncio.to_thread(post, self.conf, self._secret(), to, letter(lang, what, **v))
            except OSError as e:                  # smtplib 的錯誤也是這一種
                bad = why(e)
                if bad.startswith('SMTPRecipientsRefused 5'):      # 沒有這個收件人：多半是打錯字，不是寄信有問題
                    raise Refused('email') from None
                self.bad = now(), bad
                log.error('信寄不出去：%s', bad)
                raise Refused('mail', 503) from None
        self.bad = None

    def soon(self, to, lang, what, **v):
        """在背景寄，不等它。寄不出去的話，管理頁看得到。"""
        async def work():
            try:
                await self.send(to, lang, what, **v)
            except Refused:
                pass
        if to and self.ready:
            task = asyncio.ensure_future(work())
            self._going.add(task)
            task.add_done_callback(self._going.discard)


# ── 驗證碼 ──

class Codes:
    """寄到 Email 的 6 位數驗證碼：15 分鐘內有效，猜錯 5 次就作廢。只放在記憶體，中繼站重開的話，重新寄一次就好。

    寄信也有上限，不然別人可以用這裡一直寄信給不認識的人。
    """
    LIFE, TRIES, GAP = 15 * 60, 5, 60             # 同一個地址隔 60 秒才能再寄一次
    SAME = 5                                      # 一天最多寄幾封到同一個地址
    # 每一種信一天最多幾封：同一個網段的人，和全部加起來。分開算，才不會有人一直註冊，害別人不能重設密碼。
    # 註冊不限制人數，所以放很寬（用手機上網的人，常常很多人共用一個網段）。不能完全沒有：有人惡意一直註冊的話，寄信的信箱會被停用
    NEAR = {'join': 50, 'forgot': 10, 'email': 10}
    MOST = {'join': 500, 'forgot': 50, 'email': 50}

    def __init__(self, clock=time.monotonic):
        self._clock, self._codes, self._sent = clock, {}, deque()

    def recent(self, kind):
        """最近 24 小時的這一種信，是哪些網段的人要的，一封一個。"""
        while self._sent and self._clock() - self._sent[0][0] > DAY:
            self._sent.popleft()
        return [net for _, k, _, net in self._sent if k == kind]

    def allow(self, kind, to, net):
        """現在能不能寄。"""
        t, recent = self._clock(), self.recent(kind)
        same = [at for at, _, a, _ in self._sent if a == to]
        if same and t - same[-1] < self.GAP:
            raise Refused('soon', 429, seconds=int(self.GAP - t + same[-1]) + 1)
        if len(same) >= self.SAME:
            raise Refused('later', 429)
        if recent.count(net) >= self.NEAR[kind] or len(recent) >= self.MOST[kind]:
            raise Refused('letters', 429)

    def new(self, kind, to, net):
        """一組新的驗證碼，舊的作廢。不管最後有沒有真的寄，都算一次。"""
        self.allow(kind, to, net)
        t = self._clock()
        self._sent.append((t, kind, to, net))
        self._codes = {k: x for k, x in self._codes.items() if x[1] > t}
        code = f'{secrets.randbelow(10 ** 6):06}'
        self._codes[kind, to] = [code, t + self.LIFE, self.TRIES]
        return code

    def check(self, kind, to, code):
        """對不對。對的話還留著，因為帳號的名稱可能要重選；用完要叫 done。"""
        row = self._codes.get((kind, to))
        if row and row[1] > self._clock():
            if ''.join(str(int(c)) for c in str(code)[:40] if c.isdecimal()) == row[0]:
                return
            row[2] -= 1
            if not row[2]:
                self.done(kind, to)
        raise Refused('code')

    def done(self, kind, to):
        self._codes.pop((kind, to), None)

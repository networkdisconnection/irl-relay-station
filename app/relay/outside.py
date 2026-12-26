"""從外面看得到嗎：繞出去，再從網域進來一次，看 Cloudflare 的 Tunnel、Access 和 DNS 有沒有設好。給 ctl status 用。"""
import http.client
import socket
import ssl
from urllib.parse import urlsplit

from .mail import trouble


def ask(host, path='/'):
    """(狀態碼, 轉到哪裡, 內容)。連不到的話，狀態碼是 0，內容是原因。"""
    c = http.client.HTTPSConnection(host, timeout=8)
    try:
        c.request('GET', path, headers={'User-Agent': 'irl-relay'})
        r = c.getresponse()
        return r.status, r.getheader('Location') or '', r.read(2000).decode(errors='replace')
    except (OSError, http.client.HTTPException) as e:
        return 0, '', type(e).__name__
    finally:
        c.close()


def addresses(host):
    try:
        return {a[4][0] for a in socket.getaddrinfo(host, None, socket.AF_INET)}
    except OSError:
        return set()


def speaks_rtmp(url):
    """跟收流的主機打個招呼：連得到、憑證認得、會說 RTMP。不送金鑰。"""
    u, hello = urlsplit(url), b'\x03' + bytes(1536)
    try:
        with socket.create_connection((u.hostname, u.port or 443), 8) as s, ssl.create_default_context().wrap_socket(s, server_hostname=u.hostname) as t:
            t.sendall(hello)
            return t.recv(1) == hello[:1]
    except OSError:
        return False


def look(conf):
    """一項一項看：(有沒有設好, 說明)。不印出 IP。"""
    code, to, text = ask(conf.live_host, '/healthz')
    if code == 200 and '"irl"' in text:
        yield True, '使用者的網站從外面打得開'
    elif '.cloudflareaccess.com/' in to:
        yield False, '使用者的網站被 Access 擋住了：只有管理頁要加，live 不要加'
    elif code in (403, 429):
        yield False, f'使用者的網站被 Cloudflare 擋下來（{code}）：看 Bot Fight Mode 和安全性規則。手機定位和 OBS 的頁面也會一起被擋'
    else:
        yield False, f'使用者的網站從外面打不開（{code or text}）：看 Tunnel 有沒有連上、live 有沒有指到 http://app:8000'
    if conf.turnstile:
        if f'"{conf.turnstile}"' in ask(conf.live_host, '/api/me')[2]:
            yield True, '登入頁有 Cloudflare 的驗證'
        else:
            yield False, '登入頁還沒有 Cloudflare 的驗證：執行 ./ctl turnstile，貼上 widget 的 Secret Key'
    if conf.mail_host:
        try:
            bad = trouble(conf, conf.mail_key.read_text().strip())
        except OSError:
            bad = '還沒有寄信用的權杖：執行 ./ctl mail 貼上'
        yield not bad, bad or '可以寄信'
    code, to, text = ask(conf.admin_host)
    if code in (301, 302, 303, 307) and '.cloudflareaccess.com/' in to:
        yield True, '管理頁前面有 Cloudflare Access'
    else:
        yield False, f'管理頁沒有被 Cloudflare Access 擋下來（{code or text}）：到 Cloudflare 幫它加一個 Access 應用程式'
    node, channel = addresses(conf.node_host), addresses(f'check.{conf.in_suffix}')
    if not node or node != channel:
        yield False, f'推流網址的 DNS 沒有設好：{conf.node_id} 要是 A 記錄，*.in 要是 CNAME，指到 {conf.node_id}'
    elif node & addresses(conf.live_host):
        yield False, '推流網址是橘雲，手機推不進來：兩筆都要改成灰雲'
    else:
        yield True, '推流網址都指到同一台，是灰雲'
    if speaks_rtmp(conf.ingest):
        yield True, '連得到 Twitch'
    else:
        yield False, '連不到 Twitch，現在開播會送不出去：先看 Twitch 是不是當機，再看 ./ctl logs'

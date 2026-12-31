"""網頁打不開的時候，給人看的頁面：說發生什麼事、可以怎麼做。不寫錯誤代碼，也不寫網址和細節。

程式來問的照樣只回代號，見 web.py 的 errors()。HTTP 的狀態碼照實回，搜尋引擎和監控才看得懂。
"""
import base64
import hashlib
import re

from aiohttp import web

CHINA = re.compile(r'zh-(cn|sg|hans)', re.I)                 # 跟網站選語言的規則一樣（text.js 的 guess）
LANGS = {'tw': 'zh-Hant-TW', 'cn': 'zh-Hans'}

# 每一種：標題、說明、按鈕（空的網址＝這一頁再載入一次）
SITE = {
    'tw': ('IRL 中繼站', {
        'lost': ('找不到這個頁面', '網址可能打錯了，或這個頁面已經移走了。', [('回到首頁', '/')]),
        'bad': ('這個網址打不開', '網址太長，或內容不完整。請回到首頁，再從那裡進入。', [('回到首頁', '/')]),
        'down': ('網站暫時出了問題', '請過幾分鐘再試一次。如果一直這樣，請告訴管理員。', [('再試一次', ''), ('回到首頁', '/')]),
    }),
    'cn': ('IRL 中继站', {
        'lost': ('找不到这个页面', '网址可能打错了，或这个页面已经移走了。', [('回到首页', '/')]),
        'bad': ('这个网址打不开', '网址太长，或内容不完整。请回到首页，再从那里进入。', [('回到首页', '/')]),
        'down': ('网站暂时出了问题', '请过几分钟再试一次。如果一直这样，请告诉管理员。', [('再试一次', ''), ('回到首页', '/')]),
    }),
}
ADMIN = {
    'tw': ('中繼站管理', {
        'lost': ('找不到這個頁面', '網址可能打錯了，或這個頁面已經移走了。', [('回到管理頁', '/')]),
        'bad': ('這個網址打不開', '網址太長，或內容不完整。', [('回到管理頁', '/')]),
        'down': ('管理頁暫時出了問題', '請過幾分鐘再試一次。', [('再試一次', '')]),
        'denied': ('這個帳號不能使用管理頁', '請改用管理員的帳號登入。', [('換帳號登入', '/cdn-cgi/access/logout')]),      # Cloudflare Access 的登出
    }),
}

PAGE = '''<!DOCTYPE html>
<html lang="{lang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="robots" content="noindex">
<meta name="color-scheme" content="light dark">
<title>{title} — {name}</title>
<link rel="icon" href="/s/{build}/icon.svg" type="image/svg+xml">
<style>{style}</style>
</head>
<body>
<div class="bar"><header class="top"><h1>{name}</h1></header></div>
<main class="oops"><section>
<div class="cut" aria-hidden="true"><i></i><b></b><i></i></div>
<h2>{title}</h2>
<p>{text}</p>
<div class="acts2">{acts}</div>
</section></main>
</body>
</html>
'''


class Oops:
    """啟動時就全部做好。等出錯了才做，可能又出錯。

    樣式放在頁面裡：沒有登入管理頁的人，連樣式檔都拿不到。CSP 只放行這一段，其他的都不能載入。
    """

    def __init__(self, files, words):
        self._pages, style = {}, files.text('base.css') + files.text('oops.css')
        self._csp = (f"default-src 'none'; style-src 'sha256-{base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()}'; "
                     "img-src 'self'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'")
        for lang, (name, kinds) in words.items():
            for kind, (title, text, acts) in kinds.items():
                links = ''.join(f'<a class="btn{"" if n else " main"}" href="{to}">{what}</a>' for n, (what, to) in enumerate(acts))
                self._pages[lang, kind] = PAGE.format(lang=LANGS[lang], build=files.build, style=style, name=name, title=title, text=text, acts=links).encode()

    def page(self, request, status):
        lang = 'cn' if CHINA.match(request.headers.get('Accept-Language', '')) and ('cn', 'lost') in self._pages else 'tw'
        kind = 'down' if status >= 500 else 'bad' if status in (400, 413, 414, 431) else 'denied' if status == 403 else 'lost'
        body = self._pages.get((lang, kind)) or self._pages[lang, 'lost']
        return web.Response(status=status, body=body, content_type='text/html', charset='utf-8',
                            headers={'Cache-Control': 'no-store, no-transform', 'Content-Security-Policy': self._csp, 'Vary': 'Accept, Accept-Language'})


KEY = web.AppKey('oops', Oops)

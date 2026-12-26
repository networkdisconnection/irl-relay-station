"""從 app 的容器裡連真的 Twitch、寄信的伺服器、天氣和地名：連得到嗎、內容跟程式想的一樣嗎。不送任何金鑰。由 fresh.sh 跑。"""
import asyncio
import smtplib
import sys

import aiohttp

from relay import mail, outside
from relay.chat import parse
from relay.conf import Conf
from relay.weather import Weather

conf = Conf.load()


async def ingest():
    return await asyncio.to_thread(outside.speaks_rtmp, conf.ingest) and '憑證認得，也會說 RTMP'


async def chat():
    """匿名進官方頻道的聊天室。看到「名單結束」就是進去了。"""
    async with aiohttp.ClientSession() as http, http.ws_connect(conf.chat_url) as ws:
        for line in 'CAP REQ :twitch.tv/tags', 'NICK justinfan24680', 'JOIN #twitch':
            await ws.send_str(line)
        async for m in ws:
            if any(parse(line)[0] == '366' for line in m.data.split('\r\n')):
                return '進得去'


async def follow():
    """追隨通知要用的三個地方。這裡沒有帳號，所以前兩個只看得到「不認得」，第三個聽得到第一句話。"""
    async with aiohttp.ClientSession() as http:
        async with http.get(f'{conf.twitch_login}/validate', headers={'Authorization': 'OAuth nothing'}) as r:
            assert r.status == 401, r.status
        async with http.post(f'{conf.twitch_api}/eventsub/subscriptions', json={}, headers={'Authorization': 'Bearer nothing', 'Client-Id': 'nothing'}) as r:
            assert r.status == 401, r.status
        async with http.ws_connect(conf.twitch_events) as ws:
            m = await ws.receive_json(timeout=20)
            assert m['metadata']['message_type'] == 'session_welcome' and m['payload']['session']['id'], m['metadata']
            return '授權、訂閱、通知都連得到'


async def letters():
    """只看連不連得到、憑證認不認得，不登入。"""
    def look():
        with smtplib.SMTP('smtp.protonmail.ch', conf.mail_port, timeout=10) as s:
            s.starttls(context=mail.tls())
            s.ehlo()
            return s.has_extn('auth') and '憑證認得，可以登入'
    return await asyncio.to_thread(look)


async def weather():
    w = Weather(conf)
    try:
        await w._ask((25.0, 121.5))
        for lang in 'tw', 'cn':
            await w._name((25.05, 121.52, lang))
            await asyncio.sleep(1.5)                         # Nominatim：一秒最多一次
        now, names = w.at(25.0, 121.5), [w.city(25.05, 121.52, lang) for lang in ('tw', 'cn')]
        assert -10 < now['temp'] < 45 and names == ['臺北市', '台北市'], (now, names)
        return now, names
    finally:
        await w.close()


async def main():
    bad = 0
    for name, work in ('Twitch 收流', ingest), ('Twitch 聊天室', chat), ('Twitch 追隨通知', follow), ('Proton Mail 寄信', letters), ('天氣和地名', weather):
        for _ in range(3):                                   # 別人的服務偶爾會慢
            try:
                got = await asyncio.wait_for(work(), 30)
            except Exception as e:
                got, why = None, f'{type(e).__name__} {e}'
            else:
                why = '連不到，或憑證不認得'
            if got:
                break
            await asyncio.sleep(10)
        print('   ', '✓' if got else '✗', name, got or why)
        bad += not got
    sys.exit(bad)


asyncio.run(main())

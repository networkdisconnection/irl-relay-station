"""設定：全部從環境變數來。網域和埠都不寫死，以後加機器才不用改程式。"""
import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Conf:
    live_host: str = 'live.example.com'
    admin_host: str = 'irl-admin.example.com'
    node_host: str = 'hk1.example.com'
    in_suffix: str = 'in.example.com'
    srt_port: int = 8891
    bond_port: int = 8892         # 聚合：手機同時用兩個網路時，連到這裡
    rtmps_port: int = 1936
    web_port: int = 8443
    rtmps_open: bool = False      # 備援線路有沒有對外開
    direct_open: bool = False     # 直連的網頁入口有沒有開
    access_team: str = ''
    access_aud: str = ''
    admin_email: str = ''
    age_recipient: str = ''
    ingest: str = 'rtmps://ingest.global-contribute.live-video.net/app'
    out: str = 'rtmp://out:1935'  # 送往 ingest 的最後一段，在 out 那個容器
    mtx_api: str = 'http://mediamtx:9997'
    srt_in: str = 'mediamtx:8890'                # 聚合的手機，在 bond 那個容器合成一份之後送去哪裡
    bond_api: str = 'http://bond:8000'           # 問 bond 每支手機用了幾個網路
    roam_api: str = 'http://roam:8000'           # 問 roam 哪些連線中間換過連接埠
    weather_url: str = 'https://api.open-meteo.com/v1/forecast'
    city_url: str = 'https://nominatim.openstreetmap.org/reverse'
    chat_url: str = 'wss://irc-ws.chat.twitch.tv:443'
    twitch_id: str = ''           # 在 dev.twitch.tv 登記的 Client ID，不是秘密。沒有的話，不能連接追隨通知
    twitch_login: str = 'https://id.twitch.tv/oauth2'
    twitch_api: str = 'https://api.twitch.tv/helix'
    twitch_events: str = 'wss://eventsub.wss.twitch.tv/ws'
    turnstile: str = ''           # 登入頁的 Cloudflare 驗證：widget 的 Site Key，不是秘密。空的就沒有這個驗證
    turnstile_url: str = 'https://challenges.cloudflare.com/turnstile/v0/siteverify'
    mail_host: str = ''           # 寄信的伺服器，要支援 STARTTLS。空的就不寄信，也不能開放註冊
    mail_port: int = 587          # 隔離規則（guard/guard.nft）只開這一個
    mail_from: str = ''           # 用哪個地址寄，登入時的帳號也是它
    mail_reply: str = ''          # 回信和問題回報寄到哪裡
    stop_s: float = 120           # 手機按停止之後，多久自動下播
    lost_s: float = 0             # 0＝照每個頻道自己選的 5、10、30 分鐘
    max_users: int = 3            # 一開始最多讓幾個人直播。之後在管理頁改的，存在資料庫
    line_mbps: int = 100          # 這台主機的線路速度（單向），只用來顯示在管理頁
    db: Path = Path('/db')
    mtx: Path = Path('/conf')
    certs: Path = Path('/certs')
    backups: Path = Path('/backups')
    logs: Path = Path('/logs')
    work: Path = Path('/work')    # 跟 cards 那個容器交換圖片的地方
    tiles: Path = Path('/tiles')
    key: Path = Path('/run/secrets/dash.key')
    turnstile_key: Path = Path('/run/secrets/turnstile.key')      # widget 的 Secret Key，用 ctl turnstile 放進來
    mail_key: Path = Path('/run/secrets/mail.key')                # 寄信用的權杖，用 ctl mail 放進來
    web: Path = Path(__file__).resolve().parent.parent / 'web'

    @classmethod
    def load(cls, env=os.environ):
        d = cls()

        def get(name, default):
            return (env.get(name) or '').strip() or default

        return cls(
            live_host=get('LIVE_HOST', d.live_host), admin_host=get('ADMIN_HOST', d.admin_host),
            node_host=get('NODE_HOST', d.node_host), in_suffix=get('IN_SUFFIX', d.in_suffix),
            srt_port=int(get('SRT_PORT', d.srt_port)), bond_port=int(get('BOND_PORT', d.bond_port)), rtmps_port=int(get('RTMPS_PORT', d.rtmps_port)),
            web_port=int(get('WEB_PORT', d.web_port)), line_mbps=int(get('LINE_MBPS', d.line_mbps)),
            rtmps_open=get('RTMPS_BIND', '127.0.0.1') != '127.0.0.1',
            direct_open='direct' in get('COMPOSE_PROFILES', '').split(','),
            access_team=get('ACCESS_TEAM', ''), access_aud=get('ACCESS_AUD', ''), admin_email=get('ADMIN_EMAIL', ''),
            age_recipient=get('AGE_RECIPIENT', ''), ingest=get('INGEST', d.ingest), twitch_id=get('TWITCH_CLIENT_ID', ''),
            turnstile=get('TURNSTILE_SITE_KEY', ''),
            mail_host=get('MAIL_HOST', ''), mail_from=get('MAIL_FROM', ''), mail_reply=get('MAIL_REPLY', ''),
            stop_s=float(get('STOP_S', d.stop_s)), lost_s=float(get('LOST_S', d.lost_s)))

    @property
    def node_id(self):
        return self.node_host.split('.')[0]

    @property
    def owner(self):
        """要告訴站長的事寄到哪裡。"""
        return self.mail_reply or self.admin_email

    @property
    def cert(self):
        """RTMPS 用的憑證。沒有的話，備援線路就不開。"""
        crt, key = self.certs / 'node.crt', self.certs / 'node.key'
        return (crt, key) if crt.exists() and key.exists() else None

    def origins(self):
        """寫入動作只接受這幾個來源，要完全相同：同一個網域下還有家裡的服務。"""
        out = {f'https://{self.live_host}'}
        if self.direct_open:
            out.add(f'https://{self.node_host}:{self.web_port}')
        return out

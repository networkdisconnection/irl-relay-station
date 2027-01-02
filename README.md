# irl-relay-station

[![CI](https://github.com/networkdisconnection/irl-relay-station/actions/workflows/checks.yml/badge.svg?branch=main)](https://github.com/networkdisconnection/irl-relay-station/actions/workflows/checks.yml)

**IRL 中繼站：自己架的手機戶外直播中繼站。手機把畫面送到你的 VPS，VPS 再送到 Twitch。手機沒訊號時，觀眾會看到「馬上回來」，不會下播。**

*A self-hosted IRL relay for Twitch: phone → your VPS → Twitch, or through the streamer's own OBS. When the phone loses signal, viewers see a "be right back" card instead of the stream ending.*

## 可以做什麼 / Features

- **一支手機就能播。** iPhone 用 Moblin，Android 用 IRLwhatever、IRL Pro 或 Larix。網站會產生設定，掃 QR code 就能匯入。
- **斷線不下播。** 手機沒訊號、訊號很弱、App 停住，都會自動換成「馬上回來」的畫面，回來之後自己接上。網路太慢、畫面晚了 10 秒以上的話，會讓手機重新連線，回到現在的畫面。
- **搭配自己的 OBS。** 匯入場景範本，或接上自己原本的場景，就能從網站開播、暫離、下播，場景會自動切換。
- **同時用兩個網路**（聚合，SRTLA），其中一個斷了也能繼續播。
- **畫面資訊**：天氣、時間、速度、地圖、聊天室、追隨和訂閱的通知、語音字幕。
- **先試用，再直播。** 任何人都可以從首頁用 Email 註冊，用示範資料看看有什麼功能。能不能直播，由站長在管理頁一個一個決定，也可以隨時暫停或恢復。預設最多 3 位，可以改。

這是給站長架來讓幾位使用者用的，不是一個所有人都能直播的服務。想要的是「自己一個人用、OBS 放在家裡」的話，看另一個專案 [irl-srt-stack](https://github.com/networkdisconnection/irl-srt-stack)。

## 架構 / Architecture

```mermaid
flowchart LR
  phone["手機<br/>Moblin、IRLwhatever、Larix"]
  web["使用者的瀏覽器"]
  subgraph VPS["你的 VPS"]
    relay["中繼站<br/>沒訊號時換成「馬上回來」"]
    app["app<br/>網站、管理頁、浮層"]
  end
  obs["使用者的 OBS（選用）"]
  twitch["Twitch"]
  phone -- "SRT" --> relay
  relay -- "RTMPS" --> twitch
  relay -- "SRT" --> obs
  obs --> twitch
  obs -. "SRT，電腦打不開 Twitch 時" .-> relay
  web -- "HTTPS · Cloudflare Tunnel" --> app
  app --> relay
```

| 情況 / Case | 路徑 / Path |
|---|---|
| 只用手機 | 手機 → 中繼站 → Twitch |
| 搭配電腦的 OBS | 手機 → 中繼站 → 使用者的 OBS → Twitch |
| 電腦打不開 Twitch | 手機 → 中繼站 → 使用者的 OBS → 中繼站 → Twitch |
| 手機用兩個網路（SRTLA） | 手機 → `bond`（排好順序、合成一份）→ 中繼站，後面都一樣 |
| 途中換了連接埠 | 手機或 OBS → `roam`（認得出是同一條連線）→ 中繼站，後面都一樣 |
| 追隨通知 | `app` → Twitch 的 API（使用者自己同意過才會連） |
| 驗證碼和通知 | `app` → 你的信箱 → 使用者的信箱 |

為什麼這樣設計，寫在 [docs/decisions.md](docs/decisions.md)。

## 需要準備 / Requirements

- 一台有公網 IPv4 的 VPS：Ubuntu 24.04、Debian 13 或更新的版本、x86_64、4 GB 記憶體以上。每位使用者直播 1 小時大約用 4.5 GB 的流量（進出都算）
- 一個放在 Cloudflare 上的網域。用到的 Tunnel、Access、Turnstile 都有免費方案
- 選用：一個可以用 SMTP 寄信的信箱，例如用自己網域的 Proton Mail。要開放註冊、讓人自己重設密碼才需要
- 選用：在 Twitch 登記一個應用程式（免費），追隨通知要用

可以跟別的服務放在同一台：中繼站有自己的資料夾、容器、網路和防火牆規則表，它的容器連不到主機和其他服務。

## 開始 / Quick start

照 **[docs/setup.md](docs/setup.md)** 的順序做：先在 Cloudflare 建好 Tunnel 和 DNS，再把程式放到 VPS、填設定、啟動、檢查。每一步都寫了怎樣算成功，沒有成功就停下來，不要往下做。

## 文件 / Documentation

| 文件 / Document | 內容 / Contents |
|---|---|
| [docs/setup.md](docs/setup.md) | 裝在一台機器上、做一個可以裝的版本、更新、換一台機器 |
| [docs/operations.md](docs/operations.md) | 出狀況怎麼辦、回到上一版、從備份還原 |
| [docs/decisions.md](docs/decisions.md) | 為什麼這樣做、改的時候容易踩到的、用詞的約定 |
| [docs/obs-template.md](docs/obs-template.md) | 做 OBS 的場景範本 |
| [tests/README.md](tests/README.md) | 每一項測試在測什麼、怎麼看結果 |

## 裡面有什麼 / What is inside

| 位置 / Path | 內容 / Contents |
|---|---|
| `compose.yml`、`.env.example`、`ctl` | 七個服務、設定、管理指令 |
| `guard/` | 隔離規則：中繼站的容器連不到主機、家裡和其他服務。沒有載入就不會啟動 |
| `scripts/` | 容器裡用的：檢查隔離、轉聲音、把使用者的圖片做成離線卡 |
| `tools/` | 在家裡用的：把備份拉回來、把程式送到新機器 |
| `cards/` | 內建的離線卡，用 `make.sh` 重做，格式要跟手機送來的一樣。還有貼網址時那張預覽圖的原稿 `share.html` |
| `app/relay/` | 後端（Python、aiohttp、SQLite） |
| `app/web/site/`、`admin/`、`shared/` | 使用者的網站和浮層、管理頁、共用的樣式和小工具。沒有框架，不用編譯 |
| `tests/` | 測試，全部在 GitHub Actions 跑 |
| `docs/` | 文件 |

所有狀態都在 `data/` 和 `secrets/`，不進 git。

## 檢查 / Checks

推上去就會自動測，結果在 `ci-log/` 開頭的分支，用 git 就看得到（[tests/README.md](tests/README.md)）。整合測試會建網路、改防火牆，不要在有別的服務的機器上跑。

改東西的時候：

1. 使用者看得到的字都在 `app/web/site/tw.js`（繁體）和 `cn.js`（簡體），兩份的結構要一樣。
2. 不要手改 `data/mtx/mediamtx.yml`：它是依資料庫產生的，下次有變更就會被蓋掉。

## English summary

- **One phone is enough.** Moblin on an iPhone, or IRLwhatever, IRL Pro or Larix on Android, pushes SRT to your VPS, and the relay sends it to Twitch over RTMPS. The website makes the app's settings and a QR code to import them.
- **No signal, no ending.** When the connection is weak or gone, or the app stops, viewers see a "be right back" card. The stream goes on by itself once the phone is back.
- **Works with OBS.** Streamers can add their own OBS at home, with the scene template or with the scenes they already have, and start, pause and stop from the website.
- **Two networks at once** (bonding with SRTLA): one of them can drop out.
- **Overlays:** weather, time, speed, map, chat, follows and subscriptions, captions.
- **Accounts:** anybody can sign up with an email address and look around with demo data. The host decides on the admin page who may stream.
- **Keeps to itself:** its own folder, containers, network and firewall table. Its containers reach neither the host nor the other services on it.
- The website is in Traditional and Simplified Chinese; the admin page and the documents are in Traditional Chinese.

## 安全 / Security

> [!WARNING]
> **秘密（推流碼、passphrase、平台金鑰、連結）和座標不能出現在 log、報告、git，也不能放在 HTTP 網址的 `?` 後面。** 真實的值只放在那台主機的 `.env`、`secrets/` 和 `data/`，三個都不進 git。
>
> **Never commit `.env` or any file with real values.**

發現安全問題，請照 [SECURITY.md](SECURITY.md) 私下回報。
To report a vulnerability, see [SECURITY.md](SECURITY.md).

## 授權 / License

程式是 [MIT](LICENSE)。第三方元件各有自己的授權，見 [THIRD_PARTY.md](THIRD_PARTY.md)。跟 Twitch、Cloudflare、OBS 和上面提到的 App 都沒有關係。
The code is [MIT](LICENSE). Third-party parts have licenses of their own: [THIRD_PARTY.md](THIRD_PARTY.md). Not affiliated with Twitch, Cloudflare, OBS or the apps above.

# IRL 中繼站（irl-relay-station）

**自己架的手機戶外直播中繼站：手機把畫面送到你的 VPS，VPS 再送到 Twitch。手機沒訊號時，觀眾會看到「馬上回來」，不會下播。**

*A self-hosted IRL relay for Twitch: phone → your VPS → Twitch, or through the streamer's own OBS. When the phone loses signal, viewers see a "be right back" card instead of the stream ending. It comes with a website where streamers set everything up themselves, and an admin page for the host. The interface and the documents are in Chinese.*

```
只用手機          手機 ──SRT──▶ 中繼站 ──RTMPS──▶ Twitch
搭配電腦的 OBS    手機 ──SRT──▶ 中繼站 ──SRT──▶ 使用者的 OBS ──▶ Twitch
電腦打不開 Twitch 手機 ──SRT──▶ 中繼站 ──SRT──▶ 使用者的 OBS ──SRT──▶ 中繼站 ──RTMPS──▶ Twitch
手機用兩個網路    手機 ══SRTLA═▶ bond（排好順序、合成一份）──SRT──▶ 中繼站，後面都一樣
途中會換連接埠    手機或 OBS ──SRT──▶ roam（認得出是同一條連線）──SRT──▶ 中繼站，後面都一樣
網頁              使用者的瀏覽器、OBS 控制頁、浮層、定位 ──HTTPS──▶ Cloudflare Tunnel ──▶ app
追隨通知          app ──HTTPS──▶ Twitch 的 API（使用者自己同意過才會連）
驗證碼和通知      app ──SMTP──▶ 你的信箱 ──▶ 使用者的信箱
```

## 可以做什麼

- **一支手機就能播。** iPhone 用 Moblin，Android 用 IRLwhatever、IRL Pro 或 Larix。網站會產生設定，掃 QR code 就能匯入。
- **斷線不下播。** 手機沒訊號、訊號很弱、App 停住，都會自動換成「馬上回來」的畫面，回來之後自己接上。
- **搭配自己的 OBS。** 匯入場景範本，或接上自己原本的場景，就能從網站開播、暫離、下播，場景會自動切換。
- **同時用兩個網路**（聚合，SRTLA），其中一個斷了也能繼續播。
- **畫面資訊**：天氣、時間、速度、地圖、聊天室、追隨和訂閱的通知、語音字幕。
- **先試用，再直播。** 任何人都可以從首頁用 Email 註冊，用示範資料看看有什麼功能。能不能直播，由站長在管理頁一個一個決定，也可以隨時暫停或恢復。預設最多 3 位，可以改。

這是給站長架來讓幾位使用者用的，不是一個所有人都能直播的服務。想要的是「自己一個人用、OBS 放在家裡」的話，看另一個專案 [irl-srt-stack](https://github.com/networkdisconnection/irl-srt-stack)。

## 需要準備

- 一台有公網 IPv4 的 VPS：Ubuntu 24.04、Debian 13 或更新的版本、x86_64、4 GB 記憶體以上。每位使用者直播 1 小時大約用 4.5 GB 的流量（進出都算）
- 一個放在 Cloudflare 上的網域。用到的 Tunnel、Access、Turnstile 都有免費方案
- 選用：一個可以用 SMTP 寄信的信箱，例如用自己網域的 Proton Mail。要開放註冊、讓人自己重設密碼才需要
- 選用：在 Twitch 登記一個應用程式（免費），追隨通知要用

可以跟別的服務放在同一台：中繼站有自己的資料夾、容器、網路和防火牆規則表，它的容器連不到主機和其他服務。

## 先看哪一份

| 要做什麼 | 看這裡 |
|---|---|
| 裝在一台機器上、更新、換機器 | [DEPLOY.md](DEPLOY.md) |
| 出事了 | [HELP.md](HELP.md) |
| 為什麼這樣做、用詞的約定 | [docs/decisions.md](docs/decisions.md) |
| 做 OBS 的場景範本 | [docs/obs-template.md](docs/obs-template.md) |
| 跑測試、看結果 | [tests/README.md](tests/README.md) |
| 回報安全問題 | [SECURITY.md](SECURITY.md) |

## 裡面有什麼

| 位置 | 內容 |
|---|---|
| `compose.yml`、`.env.example`、`ctl` | 七個服務、設定、管理指令 |
| `guard/` | 隔離規則：中繼站的容器連不到主機、家裡和其他服務。沒有載入就不會啟動 |
| `scripts/` | 容器裡用的：檢查隔離、轉聲音、把使用者的圖片做成離線卡 |
| `tools/` | 在家裡用的：把備份拉回來、把程式送到新機器 |
| `cards/` | 內建的離線卡，用 `make.sh` 重做，格式要跟手機送來的一樣。還有貼網址時那張預覽圖的原稿 `share.html` |
| `app/relay/` | 後端（Python、aiohttp、SQLite） |
| `app/web/site/`、`admin/`、`shared/` | 使用者的網站和浮層、管理頁、共用的樣式和小工具。沒有框架，不用編譯 |
| `tests/` | 全部在 GitHub Actions 跑 |

所有狀態都在 `data/` 和 `secrets/`，不進 git。

## 改東西

1. 使用者看得到的字都在 `app/web/site/tw.js`（繁體）和 `cn.js`（簡體），兩份的結構要一樣。
2. 推上去就會自動測。結果在 `ci-log/checks` 和 `ci-log/rig` 分支，用 git 就看得到。
3. 不要手改 `data/mtx/mediamtx.yml`：它是依資料庫產生的，下次有變更就會被蓋掉。
4. 秘密（推流碼、passphrase、平台金鑰、連結）和座標不能出現在 log、報告、git，也不能放在 HTTP 網址的 `?` 後面。

## 授權

程式是 [MIT](LICENSE)。附在裡面的第三方檔案，授權寫在 [THIRD_PARTY.md](THIRD_PARTY.md)。跟 Twitch、Cloudflare、OBS 和上面提到的 App 都沒有關係。

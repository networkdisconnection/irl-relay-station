# 第三方元件 / Third-party components

程式是 MIT（[LICENSE](LICENSE)）。下面這些是別人的作品，各有自己的授權。
The code is MIT ([LICENSE](LICENSE)). These parts are other people's work under their own licenses.

## 放在這個 repo 裡的檔案 / Files in this repository

| 元件 / Component | 授權 / License | 檔案 / Files |
|---|---|---|
| [MapLibre GL JS](https://github.com/maplibre/maplibre-gl-js) 6.19.0，以及它包進去的程式 | BSD-3-Clause 等，全文在 `LICENSES.txt`、`LICENSE.maplibre-gl.txt` | `app/web/site/map/maplibre-gl*` |
| [PMTiles](https://github.com/protomaps/PMTiles) | BSD-3-Clause，全文在 `LICENSE.pmtiles.txt` | `app/web/site/map/pmtiles.js` |
| [Protomaps basemaps](https://github.com/protomaps/basemaps) 的樣式，改過 | BSD-3-Clause（程式）、CC0（設計），全文在 `LICENSE.protomaps-basemaps.md` | `app/web/site/map/style.json` |
| [Natural Earth](https://www.naturalearthdata.com/) 1:50m，用 `tools/mainland.py` 產生 | 公有領域 / public domain | `app/relay/mainland.json` |

授權全文都放在 `app/web/site/map/`。

## 架設時才下載的 / Downloaded when it is set up

| 元件 / Component | 授權 / License | 用在 / Used for |
|---|---|---|
| [MediaMTX](https://github.com/bluenviron/mediamtx) | MIT | 收流、轉推。映像裡有 [FFmpeg](https://ffmpeg.org/legal.html)（LGPL 或 GPL，看它怎麼編譯） |
| [cloudflared](https://github.com/cloudflare/cloudflared) | Apache-2.0 | 網頁的入口 |
| [Caddy](https://github.com/caddyserver/caddy) | Apache-2.0 | 選用：不經過 Cloudflare 的入口 |
| [Python](https://www.python.org/) | PSF License | 後端 |
| `app/requirements.txt` 列的套件：aiohttp、cryptography、argon2-cffi，和它們用到的 | Apache-2.0、MIT、BSD-3-Clause、PSF-2.0 | 後端 |
| [age](https://github.com/FiloSottile/age) | BSD-3-Clause | 加密備份 |
| [OpenStreetMap](https://www.openstreetmap.org/copyright) 的地圖資料（經 Protomaps 的 `.pmtiles`） | ODbL，© OpenStreetMap contributors | 地圖，自己放進 `data/tiles/`，畫面上會註明 |

## 執行時會連的服務 / Services used while it runs

| 服務 / Service | 用在 / Used for | 說明 / Notes |
|---|---|---|
| Twitch | 直播、聊天室、追隨和訂閱的通知 | 通知要使用者自己同意過才會連 |
| Cloudflare（Tunnel、Access、Turnstile） | 網頁的入口、管理頁的登入、登入和註冊時的驗證 | |
| [Open-Meteo](https://open-meteo.com/) | 天氣 | 資料是 CC BY 4.0，免費方案只限非商業用途 |
| [Nominatim](https://nominatim.org/)（OpenStreetMap） | 城市名稱 | |
| 你自己的信箱（SMTP） | 驗證碼和通知 | 選用 |

## 搭配使用、但不包含在這裡的 / Used with it, not included

- 手機的 App（Moblin、IRLwhatever、IRL Pro、Larix）和 OBS Studio：授權見各自的專案。
- 測試時才下載到測試的機器上：[BELABOX 的 srtla](https://github.com/BELABOX/srtla)（AGPL-3.0）、[OBS Studio](https://github.com/obsproject/obs-studio)（GPL-2.0）。

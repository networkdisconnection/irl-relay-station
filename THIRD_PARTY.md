# 第三方的東西

放在這個 repo 裡的：

| 檔案 | 來源 | 授權 |
|---|---|---|
| `app/web/site/map/maplibre-gl*` | [MapLibre GL JS](https://github.com/maplibre/maplibre-gl-js) 6.19.0，以及它包進去的程式 | BSD-3-Clause 等，全文在 `LICENSES.txt`、`LICENSE.maplibre-gl.txt` |
| `app/web/site/map/pmtiles.js` | [PMTiles](https://github.com/protomaps/PMTiles) | BSD-3-Clause，全文在 `LICENSE.pmtiles.txt` |
| `app/web/site/map/style.json` | 改自 [protomaps basemaps](https://github.com/protomaps/basemaps) 的樣式 | BSD-3-Clause（程式）、CC0（設計），全文在 `LICENSE.protomaps-basemaps.md` |
| `app/relay/mainland.json` | [Natural Earth](https://www.naturalearthdata.com/) 1:50m，用 `tools/mainland.py` 產生 | 公有領域 |

地圖資料（`.pmtiles`）不在這裡。它的內容是 [OpenStreetMap](https://www.openstreetmap.org/copyright) 的（ODbL），地圖上會註明。

執行時會用到、建映像時才下載的：[MediaMTX](https://github.com/bluenviron/mediamtx)（MIT，映像裡有 FFmpeg）、[cloudflared](https://github.com/cloudflare/cloudflared)（Apache-2.0）、[Caddy](https://github.com/caddyserver/caddy)（Apache-2.0，選用）、[Python](https://www.python.org/) 和 `app/requirements.txt` 列的套件。

天氣來自 [Open-Meteo](https://open-meteo.com/)（CC BY 4.0，免費方案只限非商業用途），城市名稱來自 [OpenStreetMap Nominatim](https://nominatim.org/)。

測試時另外用到 [BELABOX 的 srtla](https://github.com/BELABOX/srtla)（AGPL-3.0）和 [OBS Studio](https://github.com/obsproject/obs-studio)（GPL-2.0），在測試的機器上才下載，不包含在這裡。

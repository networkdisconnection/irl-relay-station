# 測試

全部在 GitHub Actions 跑。**不要在有別的服務的機器上跑**：整合測試會建網路、改防火牆、再開一個 Docker。

| 項目 | 什麼時候跑 | 測什麼 |
|---|---|---|
| `checks` | 每次推送，只跑一個整合測試的分支除外 | 語法、設定檔、隔離規則，然後單元測試和網頁（大小、文字、用真的瀏覽器走一遍）同時跑。log 裡每一行前面有寫是哪一邊的 |
| `rig` | 改到後端、Docker 或整合測試時 | 在「假的正式 VPS」上裝起來測，確認跟同一台的別的直播環境互不影響，約 35 分鐘。推到 `rig/<編號>` 分支時只跑那一個；那個 commit 要是還沒推過的，不然 GitHub 認為沒有改動，不會跑 |
| `fresh` | 跟 `rig` 一起 | 在全新的機器上照 `docs/setup.md` 的「換一台機器」做一遍，從容器裡連真的 Twitch（收流、聊天室、追隨通知）、寄信的伺服器、天氣和地名，不送金鑰，借一條臨時的 Cloudflare Tunnel 從外面繞回來，再重開 Docker、模擬重開機、還原備份 |
| `obs` | 改到控制頁、浮層、場景範本或切場景的程式時 | 裝一個真的 OBS（跟使用者電腦上的同一版，連 libsrt 也是）當使用者的電腦，約 25 分鐘。推到 `obs/7` 只跑 OBS 自己送到 Twitch 的，`obs/9` 只跑送回中繼站的 |
| `soak` | 推到 `soak/<分鐘數>` 分支 | 兩台機器的切換，再用同一條連線一直播。`soak/155` 約 3 小時 |
| `cards` | 改到 `cards/` 的程式 | 重做離線卡。做完要看圖：字型找不到時只會畫出方框，格式檢查看不出來 |

結果推到 `ci-log/<項目>` 分支，每次整個換掉。在開發的地方看：

```
git fetch origin ci-log/checks && git show FETCH_HEAD:SUMMARY.txt     # 每一項過不過
git show FETCH_HEAD:log.txt                                           # 全部的輸出
```

`checks` 和 `obs` 的截圖在 `shots/`，改過畫面就要打開來看。`checks` 沒過的測試會多一張 `FAIL-…`。`obs` 還有 OBS 自己的 log，每個測試一份（`obs-7.txt`、`obs-9.txt`）。

## 裡面有什麼

- `unit/`：後端。`all.py` 一次跑全部，每個檔案一個行程，同時跑三個。`support.py` 有假的 MediaMTX、手機、OBS、Twitch 和時鐘，一場 30 分鐘的直播幾毫秒就跑完。`phone.py` 是照協定寫的聚合手機，`post.py` 是寄信的伺服器。
- `web/check.mjs`：不開瀏覽器就能查的：匯入、繁簡文字、所有狀態的組合、檔案大小。
- `web/browser.mjs`、`serve.py`：Chrome 打開真的網站，後端是真的，手機和 Twitch 是假的。
- `web/others.mjs`：同一個網站，用 WebKit（iPhone 的 Safari 和 Moblin 裡的瀏覽器）和 Firefox 走一遍主要的操作。
- `rig/`：`up.sh` 用 network namespace 架一台假的正式 VPS：跟正式環境同一版的 Docker、真的防火牆檔案（從公開的 irl-srt-stack 拿）、正在播的正式 MediaMTX、Caddy、WireGuard 和 Mesh 對面的機器，還有收 RTMPS 的 Twitch 替身。`desk.py` 是使用者的電腦：真的 OBS，跑在假的螢幕上。聚合的手機（`test_10_bond.py`）用 BELABOX 原本的 `srtla_send`，兩個網路各自用 `tc` 弄壞。
- `nodes/`：兩台機器。切換用公開 repo 的 `failover.py`，程式不改。

單獨跑一個整合測試（在可以丟掉的 Linux 上，用 root）：

```
docker build -t irl-relay-app:dev app
REPO=<公開的 irl-srt-stack> tests/rig/up.sh
python3 tests/rig/test_2_phone.py
tests/rig/down.sh
```

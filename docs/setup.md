# 裝起來

每一步都寫了怎樣算成功，沒有成功就停下來，不要往下做。

## 裝在正式的 VPS

如果這台 VPS 也收你自己的直播（`.env` 的 `PROD_MTX`），動手前先確認沒有在播。`ctl` 自己也會檢查，正在播就不動手。

| | 做什麼 | 怎樣算成功 |
|---|---|---|
| 1 | 記下現在的樣子：`ss -lntu`、`docker ps`、`sudo nft list ruleset`，從外面掃一次 TCP | 有一份可以拿來比 |
| 2 | 把程式放到 `/opt/irl-relay`，切到要裝的版本（指令在表格下面） | `git describe` 是那個版本 |
| 3 | `./ctl init` 會建立 `.env`，照裡面的說明填好。Tunnel token 用 `./ctl token` 貼上。還沒有 token 的話，先把 `COMPOSE_PROFILES` 留空，其他的照裝；貼好再改回 `tunnel`，`./ctl up` | 權限是 600。貼的時候畫面不會顯示 |
| 4 | 再執行一次 `./ctl init`，接著 `./ctl key` | 主金鑰存進你的密碼管理器。沒有它，備份還原不了 |
| 5 | 開機服務：`sudo cp guard/irl-relay-guard.service /etc/systemd/system/`，`sudo systemctl enable --now irl-relay-guard` | `systemctl status` 是 active |
| 6 | `./ctl up` | `./ctl status` 說隔離規則有載入、網站和 MediaMTX 正常，最後幾行都是 ✓（從外面打得開、管理頁有 Access、推流網址是灰雲、連得到 Twitch；驗證和寄信有設定的話，也會看） |
| 7 | `./ctl check <家裡和其他內部服務的位址:埠>…`，再跟第 1 步比 | 中繼站的容器一個都連不到；只多了 8891/udp 和 8892/udp；從外面掃得到的 TCP 跟原本一樣；原本的規則和容器都沒變 |
| 8 | 沒有人在直播時重開機一次 | 原本的服務和中繼站都自己起來，`./ctl status` 正常 |
| 9 | 家裡一台一直開著的電腦：clone 這個 repo，每天跑一次 `tools/pull.sh <ssh 名稱> <資料夾>`。它會拿回加密的備份，和去掉 token 的 `.env`（存成 `env.txt`） | 資料夾裡有最新的備份和 `env.txt`。VPS 起不來時，要用的東西都在家裡 |
| 10 | 排程檢查這幾樣：8891 和 8892、容器和映像的版本、`inet irl_relay` 規則表、備份的日期 | 跑一次，沒有誤報 |

第 2 步的指令。只抓 main，不然會連測試結果和每一份映像都抓下來：

```
sudo install -d -o "$USER" -g "$USER" -m 750 /opt/irl-relay
git clone --single-branch https://github.com/networkdisconnection/irl-relay-station.git /opt/irl-relay
cd /opt/irl-relay && git fetch --tags && git checkout <版本>
```

用程式一次跑好幾行的話，`./ctl` 後面加 `</dev/null`，不然它會把後面的指令當成輸入讀走。

在 Cloudflare 要做的（第 3 步之前）：

1. 建一條新的 Tunnel，兩個網址：`live.<網域>` → `http://app:8000`，`irl-admin.<網域>` → `http://app:8001`。
2. `irl-admin.<網域>` 加一個 Access 應用程式，只准自己的 email。團隊名稱和 AUD 填進 `.env`。`live.<網域>` 不要加 Access，不然使用者進不來。
3. 兩筆 DNS，都是灰雲：`hk1` 是 A 記錄，指到 VPS；`*.in` 是 CNAME，指到 `hk1.<網域>`。

不要把 Cloudflare 的 DNS token 放在這台。它能改整個網域。

**追隨通知**：到 [dev.twitch.tv/console](https://dev.twitch.tv/console) 登記一個應用程式，Client Type 選 Public，把 Client ID 填進 `.env` 的 `TWITCH_CLIENT_ID`，再 `./ctl up`。它不是秘密。沒填的話，功能頁不會出現「連接 Twitch 帳號」，其他功能都正常。

**登入和註冊時的驗證**（Turnstile）：在 Cloudflare 的 Turnstile 建一個 widget，網域只填 `live.<網域>`。Site Key 填進 `.env` 的 `TURNSTILE_SITE_KEY`，再 `./ctl up`。Secret Key 用 `./ctl turnstile` 貼上，會先問 Cloudflare 對不對才存，馬上生效。接著用無痕視窗登入一次：`./ctl logs app` 沒有「沒有通過 Cloudflare 的驗證」，才算成功。少了其中一個，登入頁就沒有驗證，也不能開放註冊，其他功能都正常。不想用的話，執行 `./ctl turnstile off`。

**寄信**：註冊和忘記密碼的驗證碼、申請的結果、有新申請時通知你，都從你自己的信箱寄。信箱要支援 SMTP（587、STARTTLS）：

1. `.env` 填 `MAIL_HOST`、`MAIL_FROM`（寄件的地址，也是登入那個伺服器的帳號）和 `MAIL_REPLY`（對方回信會寄到這裡，也會顯示在網站上），再 `./ctl up`。
2. 在信箱那邊產生寄信用的權杖。Proton Mail 在「設定 → 所有設定 → IMAP/SMTP → SMTP 權杖」，伺服器是 `smtp.protonmail.ch`，只有自己網域的地址才能用，而且權杖只會顯示一次。
3. 執行 `./ctl mail` 貼上。它會先登入、寄一封測試信給你，成功才存，馬上生效。收到測試信才算成功；在垃圾信件裡的話，檢查網域的 SPF、DKIM 和 DMARC。
4. 有人申請直播的時候，通知會寄到 `ADMIN_EMAIL`。如果你平常看的是另一個信箱，到管理頁的「註冊」改，不要用轉寄的：兩個信箱會各收到一封。

不想再寄信的話，執行 `./ctl mail off`。寄出的信會留在你信箱的寄件備份裡，看得到使用者的 Email。

**開放註冊**：新裝好的時候是關著的。上面的驗證和寄信都可以用之後，在管理頁的「註冊」按「開放註冊」，或執行 `./ctl join on`。註冊的人只能用示範資料試用，在管理頁打開對方的「允許直播」才能直播。名額和聯絡方式也在那裡改。

**地圖**：把要用的地區放進 `data/tiles/`，擁有者 10001，檔名只用小寫英文、數字和 `-`，例如 `taiwan.pmtiles`。範圍寫在檔案裡，不用另外設定，放好就生效。用 [pmtiles](https://docs.protomaps.com/pmtiles/cli) 從 [Protomaps 每天的全球資料](https://maps.protomaps.com/builds/)切一塊下來，一個地區大約 60 到 250 MB。沒放的話，只會顯示走過的路線，其他功能都正常。

**不經過 Cloudflare 的入口**：有些地方連 Cloudflare 很慢或連不上時才需要。憑證在別的機器簽好，推到 `data/certs/node.crt` 和 `node.key`，擁有者 10001。`.env` 改成 `COMPOSE_PROFILES=tunnel,direct`、`RTMPS_BIND=0.0.0.0`，再 `./ctl up`。會多開 1936 和 8443，監控和手冊要一起更新。Turnstile 的 widget 也要加上 `hk1.<網域>`，不然從那裡登入都算沒有通過。

## 做一個可以裝的版本

映像由 GitHub Actions 建好、測過，再用 digest 釘在 `compose.yml`。VPS 上不建映像，所以不會搶直播的 CPU，回到上一版也真的是原本那一份。

1. 改 `app/relay/__init__.py` 的 `__version__`，管理頁會顯示它。照[語意化版本](https://semver.org/lang/zh-TW/)編號，例如 `1.1.0`：只修正錯誤加最後一碼，畫面或功能有變加中間一碼，使用者或主機要重新設定才加第一碼。
2. `app/` 有改的話，把 main 推到 `release/<版本>` 分支。`checks` 全部通過後，會把測過的那一份映像放進 `image/<digest 前 12 碼>` 分支，digest 寫在 `ci-log/checks` 的 `log.txt` 最後。
3. `compose.yml` 裡 app 的映像改成 `${APP_IMAGE:-irl-relay-app@sha256:…}`，推到 main。
4. 等 `ci-log/` 的 `checks`、`rig`、`roam`、`fresh`、`obs` 都過，而且最後一行寫「測的是 compose.yml 釘的那一份映像」。之後如果只改了測試或說明，映像和會上線的檔案都沒有變，重跑有改到的那一項就好，main 的 commit 加上 `[skip ci]`。
5. 打上標籤：`git tag -a v<版本>`，例如 `v1.1.0`，推上去。

舊的 `image/` 分支可以刪，留最近三個版本的就好。

只想跑一項時，推到 `rig/<編號>`、`obs/<編號>` 或 `roam/<編號>` 分支，編號是 `tests/rig/test_<編號>_*.py`。GitHub 只在有改到相關檔案時才跑，而新的分支如果 commit 別的分支也有，會被當成沒有改檔案，**不會跑，也沒有任何訊息**。所以先在上一版的位置建分支（`git push origin <上一版>:refs/heads/obs/7`），再把新的推上去。平常 `obs/7` 約 16 分鐘、`obs/9` 約 10 分鐘，超過還沒有結果就是沒有開始。

## 更新

1. 先從管理頁看有沒有人在直播，有的話等播完：`./ctl reset` 會讓他們斷線幾秒，而 `ctl` 只看得出你自己有沒有在播。接著執行 `./ctl backup` 留一份。
2. `git fetch --tags`，`git checkout <版本>`。看這一版有沒有新的設定，有的話照 `.env.example` 的說明填進 `.env`。這一行只會印出名稱，不會印出內容：
   `comm -13 <(grep -o '^[A-Z_]*=' .env | sort) <(grep -o '^[A-Z_]*=' .env.example | sort)`
3. `./ctl reset`。拿不到映像或規則載不進去時，會停在那裡，正在跑的服務不受影響。
4. `./ctl check`：中繼站的容器還是連不到主機和其他服務。
5. 從外面看一次：首頁的 `Cache-Control` 是 `no-cache`，裡面寫的程式網址（`/s/<記號>/app.js`）是 `immutable`。不是的話，代表 Cloudflare 改了快取的時間，瀏覽器會把新舊檔案混在一起用。
6. 不對的話，`git checkout <上一版>`，`./ctl reset`。如果新的那一版改過資料庫，要先照 [operations.md](operations.md) 把資料庫換回更新前的那一份。

## 換一台機器

平常不花錢的備案：VPS 真的起不來時，臨時租一台。這個 repo、`env.txt`（就是 `.env`，只少了 token）和最新的備份都在家裡，主金鑰在你的密碼管理器，token 從 Cloudflare 那條 Tunnel 的 Overview 複製。

1. 租一台 Ubuntu 24.04、Debian 13 或更新的版本，x86_64，4 GB 記憶體以上，只准用 SSH 金鑰登入。
2. 在家裡把程式和映像送過去：`tools/send.sh <版本> root@<新機器>`
3. 在新機器執行 `/opt/irl-relay/bootstrap.sh`。它會裝 Docker 和 nftables、裝好開機服務。不能在已經有別的服務的機器上跑。
4. `env.txt` 放成 `.env`，`PROD_MTX` 留空，`WAN_IF` 照它印出來的填，再用 `./ctl token` 貼上 token。`./ctl init` 之後放回 `secrets/dash.key`。Turnstile 的 Secret Key 和寄信的權杖不在備份裡，要用 `./ctl turnstile` 和 `./ctl mail` 再貼一次；晚一點貼也沒關係，在那之前登入頁沒有驗證，一樣登入得了，只是不能註冊，忘記密碼要由你重設。
5. 照 [operations.md](operations.md) 還原備份。
6. `./ctl status` 正常，再把 `hk1` 改指到新機器。網址和埠都沒變，使用者不用重新設定。

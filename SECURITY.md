# 安全 / Security

## 回報安全問題 / Reporting a vulnerability

請用 GitHub 的私下回報：這個 repo 的 **Security → Report a vulnerability**。不要開公開的 issue，也不要在別人架好的中繼站上試。
Please use GitHub private vulnerability reporting (Security → Report a vulnerability). Do not open a public issue, and do not test on a relay that somebody else runs.

只有最新的版本會修正。
Only the latest version gets fixes.

## 這個 repo 裡沒有、也不能有的東西

- 推流碼、passphrase、平台金鑰、連結、密碼、各種 token
- 私鑰、憑證、`.env`、資料庫、備份
- 真實的網域、公網 IP、座標、使用者的資料

真實的值只放在那台主機的 `.env`（權限 600）、`secrets/` 和 `data/`，三個都寫在 `.gitignore`。測試用的都是假的，每次跑都重新產生。

秘密不小心推上來的話，就當作已經外洩：先在管理頁重設，或照 [HELP.md](HELP.md) 換掉，再處理 git。

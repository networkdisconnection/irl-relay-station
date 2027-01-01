# 安全 / Security

## 回報安全問題 / Reporting a vulnerability

請用 GitHub 的私下回報：這個 repo 的 **Security → Report a vulnerability**。不要開公開的 issue，也不要在別人架好的中繼站上測試；照 [docs/setup.md](docs/setup.md) 可以在自己的機器上架一套。

Please use GitHub's private vulnerability reporting (**Security → Report a vulnerability**). Do not open a public issue, and do not test on a relay that somebody else runs: [docs/setup.md](docs/setup.md) sets one up on your own machine.

## 支援的版本 / Supported versions

只有最新的版本會修正。
Only the latest version gets fixes.

## 這裡沒有、也不能有的東西 / What must never be in here

- 推流碼、passphrase、平台金鑰、連結、密碼、各種 token / stream IDs, passphrases, platform keys, links, passwords, tokens of any kind
- 私鑰、憑證、`.env`、資料庫、備份 / private keys, certificates, `.env`, databases, backups
- 真實的網域、公網 IP、座標、使用者的資料 / real domains, public IP addresses, positions, anything about the people who use it

真實的值只放在那台主機的 `.env`（權限 600）、`secrets/` 和 `data/`，三個都寫在 `.gitignore`。測試用的都是假的，每次跑都重新產生。

The real values live only on the machine itself, in `.env` (mode 600), `secrets/` and `data/`. The tests make up their own each time.

## 推上去之前 / Before you push

1. `git status` 看一遍：只有你改的檔案，沒有 `.env`、金鑰、備份、截圖。
2. `git diff --cached` 看一遍：沒有真的網域、IP、座標、使用者的名稱。測試要用位址時，用文件專用的 `203.0.113.0/24`。
3. 檢查金鑰，例如用 [gitleaks](https://github.com/gitleaks/gitleaks)：

```sh
docker run --rm --network none -v "$PWD:/repo:ro" ghcr.io/gitleaks/gitleaks:v8.30.1 dir /repo --redact
```

Look through `git status` and `git diff --cached`, then scan for keys, for example with gitleaks as above.

## 秘密不小心推上去了 / If a secret was pushed

只要上過 GitHub，就當作已經外洩：

1. 馬上停下來，不要再推。
2. 換掉那個秘密：推流用的連線碼在管理頁重設，平台金鑰請使用者到 Twitch 重設，token 和寄信的權杖照 [docs/operations.md](docs/operations.md) 換。
3. 再處理 repo。不要只靠改寫 git 歷史補救：複本、快取和 fork 都可能還留著。

A secret that has reached GitHub is a leaked secret: stop, change the secret first, then deal with the repo. Rewriting the history is not enough.

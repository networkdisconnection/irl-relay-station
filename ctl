#!/usr/bin/env bash
# irl-relay 管理指令。只碰這個資料夾、自己的容器和網路，還有 inet irl_relay 這張規則表。
set -euo pipefail
cd -- "$(dirname -- "$(readlink -f -- "$0")")"
umask 077

say()   { printf '%s\n' "$*"; }
die()   { printf '%s\n' "$*" >&2; exit 1; }
root()  { if [ "$(id -u)" = 0 ]; then "$@"; else sudo -n -- "$@"; fi; }
val()   { sed -n "s/^$1=//p" .env | tail -n 1; }
dc()    { docker compose "$@"; }
alldc() { docker compose --profile '*' "$@"; }                   # 停掉時，沒有啟用的服務也一起收
app()   { dc run --rm --no-deps -T app python -m relay "$@"; }   # 服務沒開時用：另開一個用完就丟的容器

guard() { # 整張表一次換掉。載不進去就停在這裡，後面不會啟動任何東西
	root nft -D "WAN=$(val WAN_IF)" -f guard/guard.nft || die '隔離規則載不進去，沒有啟動任何東西。'
}

images() { # 映像先備好，才去動正在跑的服務
	local i
	while read -r i; do
		docker image inspect "$i" >/dev/null 2>&1 || fetch "$i" >/dev/null || die "拿不到映像 $i，沒有動任何服務。"
	done < <(dc config --images | sort -u)
}

fetch() { # app 的映像是 GitHub Actions 測過的那一份，存在這個 repo 的 image/<digest 前 12 碼> 分支
	local d=${1#irl-relay-app@sha256:}
	if [ "$d" = "$1" ]; then
		docker pull -q "$1"
	elif [ -s image.tar.zst ]; then       # 換一台機器時，跟程式一起送過來的
		docker load -q -i image.tar.zst
	else
		git fetch -q --no-tags origin "image/${d:0:12}" && git cat-file blob FETCH_HEAD:image.tar.zst | docker load -q
	fi
	docker image inspect "$1"             # 內容跟 digest 對不上，就等於沒拿到
}

quiet() { # 你自己正在直播時，不安裝、不更新、不重來
	[ "${FORCE:-}" != 1 ] || return 0
	local c; c=$(val PROD_MTX)
	{ [ -n "$c" ] && docker container inspect "$c" >/dev/null 2>&1; } || return 0      # 這台沒有正式環境
	if docker logs "$c" 2>&1 | awk '
		/MediaMTX v/ { on = "" }
		match($0, /\[conn [^]]*\]/) { id = substr($0, RSTART, RLENGTH) }
		/is publishing to path .irl./ { on = id }
		/ closed/ && id == on { on = "" }
		END { exit on == "" }'; then
		die "你的正式直播正在進行，所以沒有動任何東西。如果一定要現在執行，請用：FORCE=1 ./ctl $*"
	fi
}

ready() { # 走 Cloudflare 卻沒有 token 的話，網頁入口會一直重開
	[[ ,$(val COMPOSE_PROFILES), != *,tunnel,* ]] || [ -n "$(val TUNNEL_TOKEN)" ] || die '還沒有 Tunnel token，請先執行 ./ctl token'
}

spots() { # 這台主機的每個位址配上每個在聽的埠，加上其他容器。自己對外開的兩個埠不算
	local ip port ips ports
	for port in $(ss -Hltn | awk '{ n = split($4, a, ":"); print a[n] }' | sort -un); do
		[[ " $(val RTMPS_PORT) $(val WEB_PORT) " != *" $port "* ]] || continue
		for ip in $(ip -4 -o addr show | awk '$2 != "lo" { split($4, a, "/"); print a[1] }'); do echo "$ip:$port"; done
	done
	comm -23 <(docker ps -q --no-trunc | sort) <(alldc ps -q | sort) |
		xargs -r docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}|{{range $p, $x := .Config.ExposedPorts}}{{$p}} {{end}}' |
		while IFS='|' read -r ips ports; do
			for ip in $ips; do for port in $ports; do [[ $port != */tcp ]] || echo "$ip:${port%/tcp}"; done; done
		done
}

near() { # 主機自己連得到幾個。拿來對照：連主機都連不到的話，容器連不到就不能說明什麼
	local s
	for s; do (timeout 3 bash -c "</dev/tcp/${s%:*}/${s##*:}" 2>/dev/null && echo "$s") & done | wc -l
}

start() { dc up -d --remove-orphans --wait --wait-timeout 90 || die '有服務沒有正常啟動，請看 ./ctl status 和 ./ctl logs'; }

case "${1:-help}" in
init)
	if [ ! -f .env ]; then install -m 600 .env.example .env; die '建立了 .env。請填好之後，再執行一次 ./ctl init'; fi
	chmod 600 .env
	! grep -qE '^(LIVE_HOST|NODE_HOST|IN_SUFFIX)=.*example\.com$' .env || die '.env 裡的網域還是範例，請先填好。'
	quiet init; images
	mkdir -p data/db data/mtx data/certs data/tiles secrets backups
	if ! root test -s secrets/dash.key; then
		head -c 32 /dev/urandom | base64 | root tee secrets/dash.key >/dev/null
		say '已經產生新的主金鑰。請現在就執行 ./ctl key，把它存進密碼管理器，沒有它就無法還原備份。'
		say '如果要在這台還原舊的備份，請先把原本的主金鑰放回 secrets/dash.key。'
	fi
	root chown -R 10001:10001 data secrets
	root chmod -R u=rwX,go= data secrets
	root chown "10001:$(id -g)" backups
	root chmod 2750 backups
	chmod -R a+rX cards caddy scripts
	guard; app init
	say '準備完成，接著請執行 ./ctl up' ;;
token)     # 貼上 Cloudflare Tunnel 的 token：不會顯示，也不會留在指令紀錄和程序清單裡
	[ -t 0 ] || die '請在終端機裡自己貼上。'
	grep -qs '^TUNNEL_TOKEN=' .env || die '還沒有 .env，請先執行 ./ctl init。'
	read -rsp '貼上 Tunnel token，再按 Enter。整行安裝指令也可以，畫面不會顯示：' t; echo
	[[ $t =~ eyJ[A-Za-z0-9+/=_-]{20,} ]] && t=${BASH_REMATCH[0]} && base64 -d <<<"$t" 2>/dev/null | grep -q '"t":' || die '這不是 Tunnel 的 token，沒有改任何東西。'
	install -m 600 /dev/null .env.new           # 不只靠 umask：資料夾有預設 ACL 的話，umask 沒有用
	while IFS= read -r l; do [[ $l != TUNNEL_TOKEN=* ]] || l=TUNNEL_TOKEN=$t; printf '%s\n' "$l"; done <.env >.env.new
	mv .env.new .env
	say "存好了（${#t} 個字）" ;;
turnstile) # 登入和註冊時的 Cloudflare 驗證。Secret Key 在這裡貼上：不會顯示，也不會留在指令紀錄和程序清單裡。馬上生效，不用重新啟動
	key=secrets/turnstile.key
	if [ "${2:-}" = off ]; then root rm -f "$key"; say '關掉了，登入頁不會再有 Cloudflare 的驗證，這段期間也不能註冊。要再打開，請執行 ./ctl turnstile'; exit; fi
	[ -t 0 ] || die '請在終端機裡自己貼上。'
	site=$(val TURNSTILE_SITE_KEY)
	[ -n "$site" ] || die '請先把 widget 的 Site Key 填進 .env 的 TURNSTILE_SITE_KEY，再執行 ./ctl up。'
	read -rsp '貼上 widget 的 Secret Key，再按 Enter。畫面不會顯示：' t; echo
	[ "$t" != "$site" ] || die '這是 Site Key，要貼的是 Secret Key。沒有改任何東西。'
	[[ $t =~ ^[0-9]x[A-Za-z0-9_-]{28,}$ ]] || die '這不是 Secret Key，沒有改任何東西。它在 Cloudflare 的 Turnstile → 這個 widget → 設定。'
	dc exec -T app python -m relay turnstile <<<"$t" || die '沒有改任何東西。'
	root rm -f "$key"                            # Ubuntu 26.04 的 install，不能把 /dev/stdin 寫進已經有的檔案
	root install -m 600 -o 10001 -g 10001 /dev/stdin "$key" <<<"$t"
	say '存好了，登入頁現在就有 Cloudflare 的驗證。請用無痕視窗登入一次，確認可以用。' ;;
mail)      # 寄驗證碼和通知用的信箱。權杖在這裡貼上，跟上面一樣：不會顯示，也不會留下紀錄，馬上生效
	key=secrets/mail.key
	if [ "${2:-}" = off ]; then root rm -f "$key"; say '關掉了，不會再寄信。這段期間不能註冊，忘記密碼的人也要請你重設。要再打開，請執行 ./ctl mail'; exit; fi
	[ -t 0 ] || die '請在終端機裡自己貼上。'
	from=$(val MAIL_FROM)
	{ [ -n "$from" ] && [ -n "$(val MAIL_HOST)" ]; } || die '請先在 .env 填好 MAIL_HOST 和 MAIL_FROM，再執行 ./ctl up。'
	read -rsp "貼上 $from 寄信用的權杖，再按 Enter。畫面不會顯示：" t; echo
	t=${t//[[:space:]]/}
	[ -n "$t" ] || die '沒有收到任何內容，所以沒有改任何東西。'
	say '正在登入，並寄一封測試信給你……'
	dc exec -T app python -m relay mail <<<"$t" || die '沒有改任何東西。'
	root rm -f "$key"
	root install -m 600 -o 10001 -g 10001 /dev/stdin "$key" <<<"$t"
	to=$(val MAIL_REPLY)
	say "存好了。測試信寄到 ${to:-$(val ADMIN_EMAIL)}，請確認有沒有收到。有的話，就可以到管理頁開放註冊。" ;;
up)
	quiet up; ready; images; guard; start; say '已啟動' ;;
down)      # 懷疑影響到正式環境時用這個：中繼站整個停掉，資料留著
	alldc down --remove-orphans ;;
reset)     # 倒掉重來，資料留著
	quiet reset; ready; images; alldc down --remove-orphans; guard; start; say '已重新啟動' ;;
status)
	if root nft list table inet irl_relay >/dev/null 2>&1; then say '隔離規則：有載入'; else say '隔離規則：沒有載入！執行 ./ctl up'; fi
	dc ps; dc exec -T app python -m relay health
	[[ ,$(val COMPOSE_PROFILES), != *,tunnel,* ]] || dc exec -T app python -m relay outside ;;      # 繞出去從網域進來一次
check)     # 從中繼站的容器裡面，連連看主機、其他容器，還有你另外給的 <位址:埠>：要一個都不通。每次更新之後跑一次，約半分鐘
	shift
	root nft list table inet irl_relay >/dev/null 2>&1 || say '隔離規則沒有載入！中繼站的容器一分鐘內會自己停下來。執行 ./ctl up'
	mapfile -t all < <(spots; for s; do echo "$s"; done)
	n=$(near "${all[@]}")
	say "主機、其他容器和你給的，共 ${#all[@]} 個位址和埠。主機自己連得到 $n 個"
	[ "$n" -gt 0 ] || die '連主機自己也都連不到，所以無法比較。'
	bad=0
	for box in app mediamtx cards out bond roam; do
		got=$(dc exec -T "$box" sh -s -- "${all[@]}" <scripts/knock.sh) && [[ $got = *"試了 ${#all[@]} 個" ]] || die "✗ $box 裡面沒有試完，請用 ./ctl status 確認它有沒有在執行"
		got=$(grep -v 試了 <<<"$got" | sort | tr '\n' ' ' || true)
		if [ -z "$got" ]; then say "✓ $box 一個都連不到"; else say "✗ $box 連得到：$got"; bad=1; fi
	done
	[ $bad = 0 ] || die '隔離沒有生效！請先執行 ./ctl down，再查原因。' ;;
logs)
	dc logs --tail=100 -f "${@:2}" ;;
backup)    # 加密的備份，放在 backups/
	dc exec -T app python -m relay backup ;;
restore)   # 給解密後的備份檔，或用 - 從標準輸入讀（這樣解密後的內容不會寫到這台的磁碟）
	# 後面再加使用者的代號（管理頁按「管理」，寫在最下面。不是名字旁邊的編號）：只換那個人的功能設定和紀錄，大家的直播都不會斷
	f=${2:-} who=${3:-}
	{ [ "$f" = - ] || [ -s "$f" ]; } && [[ $who =~ ^[0-9]*$ ]] || die '用法：./ctl restore <解密後的備份檔> [使用者的代號]，或 … | ./ctl restore - [使用者的代號]'
	quiet restore; images
	if [ "$f" = - ]; then app restore-check $who; else app restore-check $who <"$f"; fi      # 檔案壞了、主金鑰不對，都停在這裡，沒有動任何資料
	if [ -n "$who" ]; then dc stop app; else alldc down --remove-orphans; fi
	guard; app restore-commit $who; start; say '已還原' ;;
key)       # 給人存進密碼管理器
	[ -t 1 ] || die '主金鑰只能在終端機裡查看。'
	say '主金鑰（存好之後，請把畫面清掉）：'; root cat secrets/dash.key ;;
invite)    # Cloudflare 的管理頁不能用時的備案
	[ -n "${2:-}" ] || die '用法：./ctl invite <暱稱>'
	dc exec -T app python -m relay invite "$2" ;;
join)      # 開放或停止註冊，平常在管理頁按就好。這是管理頁打不開時的備案
	[[ ${2:-} =~ ^(on|off)$ ]] || die '用法：./ctl join on|off'
	dc exec -T app python -m relay join "$2" || die '沒有改任何東西。要先設定好 ./ctl turnstile 和 ./ctl mail，才能開放註冊。'
	if [ "$2" = on ]; then say '已開放註冊'; else say '已停止開放註冊，已經註冊的人不受影響'; fi ;;
wipe)      # 全部刪光，只留程式、.env 和備份
	n=$(val PROJECT)
	read -rp "這會刪除所有帳號、連線碼、設定和主金鑰。如果主金鑰沒有另外保存，舊的備份就再也打不開。請輸入 $n 確認：" a
	[ "$a" = "$n" ] || die '已取消，沒有刪除任何東西'
	img=$(dc config --images | grep irl-relay-app || true)
	alldc down --remove-orphans -v
	root rm -rf -- data secrets
	root nft destroy table inet irl_relay
	[ -z "$img" ] || docker image rm "$img" >/dev/null 2>&1 || true
	say '已全部刪除' ;;
*)
	say '用法：./ctl init|token|turnstile [off]|mail [off]|up|down|reset|status|check [位址:埠 …]|logs|backup|restore <檔案或 -> [代號]|key|invite <暱稱>|join on|off|wipe' ;;
esac

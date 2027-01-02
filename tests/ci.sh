#!/usr/bin/env bash
# GitHub Actions 跑的檢查。每一項印 PASS 或 FAIL，有沒過的就以 1 結束。
#   tests/ci.sh checks   語法、設定檔、單元測試、網頁（每次推送都跑）
#   tests/ci.sh rig      在假的正式 VPS 上裝起來測（約 35 分鐘，要 root）
#   tests/ci.sh fresh    在全新的機器上，照 docs/setup.md 的「換一台機器」做一遍（要 root）
#   tests/ci.sh obs      真的 OBS：有電腦的兩種走法（約 20 分鐘，要 root）
#   tests/ci.sh roam     連到一半換了連接埠的人（約 30 分鐘，要 root）
#   tests/ci.sh soak     兩台機器的切換，再用同一條連線一直播（推到 soak/<分鐘數> 分支才跑，要 root）
#   tests/ci.sh cards    重做離線卡（改了 cards/make.sh 才跑，要 root）
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
OUT=${CI_OUT:-$PWD/ci-out}
mkdir -p "$OUT"
export NOTES=$OUT/notes.txt      # 有東西沒測到的話，測試寫在這裡，會放進摘要
PUBLIC_REPO=https://github.com/networkdisconnection/irl-srt-stack.git
PUBLIC_COMMIT=d9db2a80fb8f6eba9d3e56618ff9b3906f57264c81375641f5f21cdcd896de3b
LANES=$(mktemp -d)
results=() lanes=()
bad=0

step() { # <名稱> <指令…>
	local name=$1 t=$SECONDS rc
	shift
	echo "══ $name（$(TZ=Asia/Taipei date +%T)）"      # 有寫時間，被 GitHub 中斷時才看得出是哪一步卡住
	"$@"
	rc=$?
	[[ $rc != 124 && $rc != 137 ]] || stuck
	if [ $rc = 0 ]; then results+=("PASS  $name（$((SECONDS - t)) 秒）"); else results+=("FAIL  $name（$((SECONDS - t)) 秒）"); bad=1; fi
}
stuck() { # 超過時間，被 timeout 停掉的：留下當時的樣子。最後一段是誰在等磁碟或核心
	echo "   卡住了（$(TZ=Asia/Taipei date +%T)）"
	uptime
	free -m
	df -h / | tail -n 1
	ps -eo pid,stat,etimes,wchan:24,args | awk 'NR == 1 || $2 ~ /^D/' | cut -c1-160
	as_root dmesg | tail -n 20
}
lane() { # <名稱> <函式>：這一串跟別串同時跑。每一行前面都有名稱，被中斷時才看得出是哪一串；結果先記在檔案裡，join 再收回來
	{ results=(); bad=0; "$2"; printf '%s\n' "${results[@]}" > "$LANES/$1"; } 2>&1 | sed -u "s/^/$1｜/" &
	lanes+=("$1")
}
join() {
	local one
	wait
	for one in "${lanes[@]}"; do
		if [ -s "$LANES/$one" ]; then mapfile -t -O "${#results[@]}" results < "$LANES/$one"; else results+=("FAIL  $one（中途停掉了）"); fi
	done
	! printf '%s\n' "${results[@]}" | grep -q '^FAIL' || bad=1
}
finish() {
	echo '══ 結果'
	{
		printf '%s\n' "${results[@]}"
		[ ! -s "$NOTES" ] || cat "$NOTES"
		[ -z "${PINNED+x}" ] || { [ "$PINNED" = 1 ] && echo '測的是 compose.yml 釘的那一份映像' || echo '映像是現做的，這一版還不能放上正式環境'; }
	} | tee "$OUT/result.txt"
	exit $bad
}
as_root() { if [ "$(id -u)" = 0 ]; then "$@"; else sudo "$@"; fi; }
apt() { as_root env DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1 timeout -k 5 "$1" apt-get -q -o Acquire::http::Timeout=15 -o Acquire::Retries=2 "${@:2}" >/dev/null; }
update() { apt 60 update || apt 60 update || apt 120 update; }
packages() { # 裝套件。Ubuntu 的鏡像站偶爾會卡住不動，卡到超過時間上限，所以先只下載：90 秒沒抓完就重來，抓到一半的會接著抓
	local i
	for i in 1 2 3 4 5; do
		apt 90 install -y --no-install-recommends --download-only "$@" && { apt 300 install -y --no-install-recommends "$@"; return; }
		echo "   第 $i 次沒有抓完"
		[ "$i" != 2 ] || { as_root sed -i 's/azure\.archive/archive/' /etc/apt/apt-mirrors.txt /etc/apt/sources.list /etc/apt/sources.list.d/* 2>/dev/null; update; }      # 換一個鏡像站
	done
	return 1
}
image() { sed -n "s#^ *image: \($1[^ ]*\)#\1#p" compose.yml; }

shell_scripts() {
	local f files rc=0
	mapfile -t files < <(echo ctl; git ls-files '*.sh')
	for f in "${files[@]}"; do bash -n "$f" || rc=1; done
	shellcheck -S warning "${files[@]}" || rc=1
	return $rc
}
python_syntax() { git ls-files -z '*.py' | xargs -0 python3 -I <(cat <<'P'
import ast, sys
bad = 0
for f in sys.argv[1:]:
    try:
        tree = ast.parse(open(f, encoding='utf-8').read(), f)
    except SyntaxError as e:
        print(e); bad = 1; continue
    used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {n.value.id for n in ast.walk(tree) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)}
    text = open(f, encoding='utf-8').read()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                name = (a.asname or a.name).split('.')[0]
                if name not in used and '__all__' not in text and 'noqa' not in text.splitlines()[n.lineno - 1]:
                    print(f'{f}:{n.lineno} 沒有用到 {name}'); bad = 1
sys.exit(bad)
P
); }
compose_file() {
	cp .env.example "$OUT/env"
	docker compose --env-file "$OUT/env" --profile '*' config -q || return 1
	! docker compose --env-file "$OUT/env" --profile '*' config --images | grep -v irl-relay-app | grep -v '@sha256:' || { echo '有映像沒釘 digest'; return 1; }
	! git ls-files | xargs grep -nE '^ *privileged: *true|docker\.sock:' -- 2>/dev/null
}
firewall_file() {
	sudo nft -c -D WAN=eth0 -f guard/guard.nft || return 1
	! sudo nft -c -f guard/guard.nft 2>/dev/null || { echo '沒有指定網卡，居然載得進去'; return 1; }
	sudo install -D guard/guard.nft /opt/irl-relay/guard/guard.nft
	systemd-analyze verify guard/irl-relay-guard.service
}
caddy_file() {
	openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 2 -subj /CN=hk1.example.com -keyout "$OUT/node.key" -out "$OUT/node.crt" 2>/dev/null
	chmod 644 "$OUT/node.key"
	docker run --rm --network none -e NODE_HOST=hk1.example.com -v "$PWD/caddy/Caddyfile:/etc/caddy/Caddyfile:ro" -v "$OUT:/certs:ro" "$(image caddy)" \
		caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
}
build() { # compose.yml 釘的映像，如果就是從現在這份 app/ 做的，就測它本人。不然現做一份
	local d b source
	d=$(sed -n 's/.*irl-relay-app@sha256:\([0-9a-f]\{12\}\).*/\1/p' compose.yml) b=origin/image/$d source=$(git rev-parse HEAD:app) || return 1
	export PINNED=0
	if [ -n "$d" ] && [ "$(git cat-file blob "$b:source" 2>/dev/null)" = "$source" ]; then
		git cat-file blob "$b:image.tar.zst" | docker load -q && docker tag "irl-relay-app:${source:0:12}" irl-relay-app:dev && PINNED=1
	else
		docker build -q --provenance=false -t irl-relay-app:dev app
	fi
}
export_image() { # 推到 release/** 分支時：把剛剛測過的這一份留下來。publish-log.sh 會放進 image/<digest 前 12 碼> 分支
	local source d
	source=$(git rev-parse HEAD:app) && mkdir -p "$OUT/image" && docker tag irl-relay-app:dev "irl-relay-app:${source:0:12}" && docker save -o "$OUT/app.tar" "irl-relay-app:${source:0:12}" || return 1
	d=$(tar xOf "$OUT/app.tar" index.json | python3 -I -c 'import json, sys; [m] = json.load(sys.stdin)["manifests"]; print(m["digest"])') || return 1
	zstd -q -19 -T0 --rm "$OUT/app.tar" -o "$OUT/image/image.tar.zst" && echo "$source" > "$OUT/image/source" && echo "$d" > "$OUT/image/digest"
	echo "compose.yml 的 app 改成 irl-relay-app@$d（$(du -h "$OUT/image/image.tar.zst" | cut -f1)）"
}
unit() { # 跟正式環境一樣的限制：非 root、唯讀、沒有任何 capability
	docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges --tmpfs /tmp:mode=1777 --cpu-shares 256 \
		-v "$PWD/tests/unit:/tests:ro" -v "$PWD/cards:/cards:ro" -e PYTHONWARNINGS=error::ResourceWarning irl-relay-app:dev python /tests/all.py
}
unit_lane() { step '單元測試' unit; }
web_lane() {
	step '網頁：大小、文字、外部資源' web
	step '網頁：用瀏覽器跑一遍' browser
	step '網頁：WebKit（iPhone）和 Firefox' others
}
web() { node --no-warnings --experimental-vm-modules tests/web/check.mjs; }
browser() { # Chrome 是 runner 本來就有的。中文字型：量版面用；zbar：確認 QR code 真的掃得到
	update && packages fonts-noto-cjk zbar-tools || return 1
	CI_OUT=$OUT timeout -k 20 900 node tests/web/browser.mjs      # 平常 10 分鐘
}
others() { # iPhone 的瀏覽器都是 WebKit。Firefox 是 runner 本來就有的
	packages webkitgtk-webdriver libwebkit2gtk-4.1-0 xvfb xauth fonts-noto-cjk fonts-noto-color-emoji || return 1
	grep -q live.irl.test /etc/hosts || echo '127.0.0.1 live.irl.test' | sudo tee -a /etc/hosts >/dev/null
	CI_OUT=$OUT timeout -k 20 600 xvfb-run -a -s '-screen 0 1600x1200x24' node tests/web/others.mjs
}

tools() {
	update && packages ffmpeg nftables dnsmasq-base age curl openssl iproute2 ethtool || return 1
	modprobe sch_netem 2>/dev/null || { packages "linux-modules-extra-$(uname -r)" && modprobe sch_netem; }      # 弄壞線路用的
}
srtla_phone() { # 聚合的手機：BELABOX 原本的程式，手機的 App 都照它做。授權是 AGPL，只在這裡編譯來測試，不會放進映像
	local one
	mkdir -p /tmp/srtla || return 1
	for one in common.c:61bb31c7dd2d5949e32f8eaa2d6fd3479314da2d72c254eb5930f3c8f764bc86 common.h:1f0753de8cd83826daf650cef68d0c5ceb8e46eda9cb1a7e81e4fe8bd4cac800 \
		srtla_send.c:cd2c66b30113349ae616d550238681f90d311fc7e6a608aae6deb1c07f520dd3; do
		curl -fsSL --retry 3 -o "/tmp/srtla/${one%:*}" "https://raw.githubusercontent.com/BELABOX/srtla/37862da3d0c13b46956efd3f88877053293d97d6/${one%:*}" &&
			echo "${one#*:}  /tmp/srtla/${one%:*}" | sha256sum -c --quiet || return 1
	done
	gcc -O2 '-DVERSION="test"' -o /tmp/srtla/srtla_send /tmp/srtla/srtla_send.c /tmp/srtla/common.c
}
real_obs() { # 官方的安裝檔，跟使用者在電腦上裝的同一版
	curl -fsSL --retry 3 --speed-limit 20000 --speed-time 20 -o /tmp/obs.deb https://github.com/obsproject/obs-studio/releases/download/33.0.3/OBS-Studio-33.0.3-Ubuntu-26.04-x86_64.deb &&
		echo '5056f517efafcf720047fb3848e5c04398ddbd9caea548f5e2024ed32c97689a  /tmp/obs.deb' | sha256sum -c --quiet &&
		packages /tmp/obs.deb xvfb libnss3-tools libgl1-mesa-dri libegl-mesa0 fonts-noto-cjk && ldconfig && old_srt
}
old_srt() { # Windows 和 Mac 的 OBS 帶的 libsrt 是 1.5.2。Ubuntu 的是 1.5.4，它有一個錯，會讓 OBS 送出去的畫面跟著斷（docs/decisions.md）
	local one
	for one in gnutls:e984b110087c17f8ba3fc41f2d0946923dfb98ec3e95f8c62f4785574ea421b7 openssl:689dc1f3542ee40897184d5701c00a74607107f1bcbe2d4ae243a9ec276e4ade; do
		curl -fsSL --retry 3 -o /tmp/srt.deb "https://old-releases.ubuntu.com/ubuntu/pool/universe/s/srt/libsrt1.5-${one%:*}_1.5.2-1_amd64.deb" &&
			echo "${one#*:}  /tmp/srt.deb" | sha256sum -c --quiet && as_root dpkg-deb -x /tmp/srt.deb /opt/srt || return 1
	done
}
card_tools() { update && packages ffmpeg fonts-noto-cjk fontconfig; }
public_repo() {
	[ -d "$1" ] && return
	git init -q --object-format=sha256 "$1" && git -C "$1" fetch -q --no-tags --depth 1 "$PUBLIC_REPO" "$PUBLIC_COMMIT" && git -C "$1" checkout -q --detach FETCH_HEAD
}
rig_up() { REPO=/tmp/irl-srt-stack timeout -k 20 600 tests/rig/up.sh; }
card_format() { # <資料夾>：跟手機送來的格式一樣才接得起來。影像沒有 B 幀，聲音是 48 kHz 立體聲
	local f size rc=0
	for f in landscape:1920,1080 portrait:1080,1920; do
		size=${f#*:} f=$1/offline-${f%:*}.mp4
		[ "$(ffprobe -v error -show_entries stream=codec_name,profile,width,height,has_b_frames,pix_fmt,r_frame_rate,sample_rate,channels -of csv=p=0 "$f")" = \
			"$(printf 'h264,High,%s,0,yuv420p,30/1\naac,LC,48000,2,0/0' "$size")" ] || { ffprobe -v error -show_streams -of compact "$f"; echo "$f 的格式不對"; rc=1; }
	done
	return $rc
}
card_picture() { # 給人看的：每秒一格
	local f
	for f in "$OUT"/cards/*.mp4; do ffmpeg -hide_banner -loglevel error -y -i "$f" -vf 'fps=2,scale=480:-1,tile=5x2' -frames:v 1 "${f%.mp4}.png" || return 1; done
}
rig_logs() { # 出問題時要看的
	export DOCKER_HOST=unix:///tmp/irl-rig/docker.sock
	timeout 30 docker compose ps -a; timeout 60 docker compose logs --tail 60; timeout 30 docker compose exec -T mediamtx tail -n 200 /logs/mediamtx.log; tail -n 40 /tmp/irl-rig/*.log
}
rig_test() { # <編號> <名稱> [參數…]。推到 rig/<編號>、obs/<編號>、roam/<編號> 分支時，只跑那一個
	[[ ! ${GITHUB_REF_NAME:-} =~ ^(rig|obs|roam)/[0-9]+$ || ${GITHUB_REF_NAME#*/} = "$1" ]] || return 0
	step "$2" env PYTHONFAULTHANDLER=1 timeout -k 20 -s ABRT 1200 python3 tests/rig/test_"$1"_*.py "${@:3}"      # 平常最久 11 分鐘。卡住的話，會印出停在哪一行
	[[ ${results[-1]} != FAIL* ]] || (rig_logs > "$OUT/rig-logs-$1.txt" 2>&1)      # 後面的測試會重建容器，所以沒過的當場留一份
}
obs_log() { # <編號>。下一個測試會清掉 OBS 自己的紀錄，所以跑完一個就先留一份
	cat /tmp/irl-rig/obs/.config/obs-studio/logs/*.txt > "$OUT/obs-$1.txt" 2>/dev/null || rm -f "$OUT/obs-$1.txt"
}

case "${1:-}" in
checks)
	step '指令檔' shell_scripts
	step 'Python 語法' python_syntax
	step 'compose.yml' compose_file
	step '隔離規則和開機服務' firewall_file
	step 'Caddyfile' caddy_file
	step '建 app 的映像' build
	echo "這台機器有 $(nproc) 核，所以單元測試和網頁同時跑"
	lane 單元 unit_lane
	lane 網頁 web_lane
	join
	[[ $bad = 0 && ${GITHUB_REF_NAME:-} = release/* ]] && step '留下映像' export_image ;;
rig)
	step '工具' tools
	step '聚合的手機' srtla_phone
	step '公開 repo 的防火牆檔案' public_repo /tmp/irl-srt-stack
	step '建 app 的映像' build
	step '架假的正式 VPS' rig_up
	if [ $bad = 0 ]; then
		export CI_OUT=$OUT
		rig_test 1 '跟正式環境放在同一台'
		rig_test 2 '一支手機'
		rig_test 3 '反覆切換' 6
		rig_test 4 '影音同步和用量'
		rig_test 5 '沒有隔離就不啟動'
		rig_test 6 '上路會遇到的'
		rig_test 8 '電腦打不開 Twitch'
		rig_test 10 '聚合：同時用兩個網路'
	fi
	step '離線卡的格式' card_format cards
	rig_logs > "$OUT/rig-logs.txt" 2>&1
	timeout -k 10 90 tests/rig/down.sh ;;
fresh)
	step '建 app 的映像' build
	printf 'Acquire::http::Timeout "15";\nAcquire::Retries "3";\n' > /etc/apt/apt.conf.d/99ci      # bootstrap.sh 自己裝套件，也不要等太久
	step '全新的機器' timeout -k 20 900 tests/fresh.sh ;;
obs)
	step '工具' tools
	step '裝 OBS' real_obs
	step '公開 repo 的防火牆檔案' public_repo /tmp/irl-srt-stack
	step '建 app 的映像' build
	step '架假的正式 VPS' rig_up
	if [ $bad = 0 ]; then
		export CI_OUT=$OUT
		rig_test 7 '真的 OBS，自己送到 Twitch'
		obs_log 7
		rig_test 9 '真的 OBS，送回中繼站'
		obs_log 9
	fi
	rig_logs > "$OUT/rig-logs.txt" 2>&1
	timeout -k 10 90 tests/rig/down.sh ;;
roam) # 先測換了連接埠會怎樣，再把每個人都當作換過（ROAM=1），同樣的測試全部經過 roam 再跑一遍
	step '工具' tools
	step '裝 OBS' real_obs
	step '公開 repo 的防火牆檔案' public_repo /tmp/irl-srt-stack
	step '建 app 的映像' build
	step '架假的正式 VPS' rig_up
	if [ $bad = 0 ]; then
		export CI_OUT=$OUT
		rig_test 11 '連到一半換了連接埠'
		export ROAM=1
		rig_test 2 '經過 roam：一支手機'
		rig_test 8 '經過 roam：電腦打不開 Twitch'
		rig_test 9 '經過 roam：真的 OBS，送回中繼站'
		obs_log 9
	fi
	rig_logs > "$OUT/rig-logs.txt" 2>&1
	timeout -k 10 90 tests/rig/down.sh ;;
soak)
	step '工具' tools
	step '公開 repo 的防火牆檔案' public_repo /tmp/irl-srt-stack
	step '建 app 的映像' build
	step '架假的正式 VPS' rig_up
	if [ $bad = 0 ]; then
		step '兩台機器' env FAILOVER=/tmp/irl-srt-stack/pi/srt-failover/failover.py python3 tests/nodes/test_two_nodes.py 3
		minutes=${GITHUB_REF_NAME:-}
		minutes=${minutes#soak/}
		[[ $minutes =~ ^[0-9]+$ ]] || minutes=155
		step "同一條連線播 $minutes 分鐘" python3 tests/rig/soak.py "$minutes"
	fi
	rig_logs > "$OUT/rig-logs.txt" 2>&1
	timeout -k 10 90 tests/rig/down.sh ;;
cards)
	step '工具' card_tools
	step '做離線卡' cards/make.sh "$OUT/cards"
	step '格式' card_format "$OUT/cards"
	step '給人看的圖' card_picture ;;
*)
	echo '用法：tests/ci.sh checks|rig|fresh|obs|roam|soak|cards'; exit 2 ;;
esac
finish

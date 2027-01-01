#!/usr/bin/env bash
# 在全新的機器上，照 docs/setup.md 的「換一台機器」做一遍，再重開 Docker、模擬重開機、還原備份。
# 裝好 Docker 之後，都用一般帳號加 sudo 來做：正式的 VPS 就是這樣。
#
# GitHub Actions 的機器用完就丟，剛好當一台新機器：先把它原本的 Docker 整個拿掉。
# 不要在別的地方跑：它會刪掉 Docker 和所有容器，再裝進 /opt/irl-relay。
# shellcheck disable=SC2034    # 有些變數用在 eval 裡
set -uo pipefail
[ "${GITHUB_ACTIONS:-}" = true ] && [ "$(id -u)" = 0 ] || { echo '只能在 GitHub Actions 上用 root 跑'; exit 1; }
cd "$(dirname "$0")/.." || exit 1
bad=0
ok() { if "${@:2}"; then echo "   ✓ $1"; else echo "   ✗ $1"; bad=1; fi; }
me() { runuser -u deploy -- env HOME=/home/deploy "$@"; }
healthy() {
	for _ in $(seq 90); do [[ $(me ./ctl status 2>/dev/null) = *正常* ]] && return; sleep 1; done
	me ./ctl status; docker compose logs --tail 20; return 1
}
build() { [ "${PINNED:-}" = 1 ] || docker build -q -t irl-relay-app:dev app >/dev/null; }      # 釘的映像不是現在這份程式做的：現做一份
started() { docker inspect -f '{{.State.StartedAt}}' irl-relay-app-1 irl-relay-mediamtx-1 irl-relay-cards-1 irl-relay-out-1 irl-relay-bond-1 irl-relay-roam-1; }
loaded() { nft list table inet irl_relay >/dev/null 2>&1; }

echo '── 變成一台沒有 Docker 的機器'
docker ps -aq | xargs -r docker rm -f >/dev/null
dpkg-query -W -f '${Package}\n' 'docker*' 'moby*' 'containerd*' runc 2>/dev/null | xargs -r apt-get purge -yq >/dev/null 2>&1
rm -rf /var/lib/docker /var/lib/containerd /etc/docker /etc/apt/sources.list.d/docker* /usr/local/lib/docker /usr/libexec/docker ~/.docker
hash -r
ok '真的沒有了' eval '! command -v docker >/dev/null'

echo '── 把程式送過去，跟 tools/send.sh 做的一樣'
mkdir -p /opt/irl-relay && git archive HEAD | tar x -C /opt/irl-relay
if [ "${PINNED:-}" = 1 ]; then
	git cat-file blob "origin/image/$(sed -n 's/.*irl-relay-app@sha256:\([0-9a-f]\{12\}\).*/\1/p' compose.yml):image.tar.zst" > /opt/irl-relay/image.tar.zst
fi
cd /opt/irl-relay || exit 1

echo '── bootstrap.sh'
t=$SECONDS
./bootstrap.sh > /tmp/bootstrap.log 2>&1 || { cat /tmp/bootstrap.log; exit 1; }
tail -n 1 /tmp/bootstrap.log; docker version -f 'Docker {{.Server.Version}}'; docker info -f '{{.Driver}}'
wan=$(sed -n 's/.*WAN_IF 填 \([^。]*\)。.*/\1/p' /tmp/bootstrap.log)
ok '開機服務在跑，規則載入了' eval 'systemctl is-active -q irl-relay-guard && loaded'
ok '開機時，規則比 Docker 先載入' eval '[[ $(systemctl show -p Before irl-relay-guard) = *docker.service* ]] && systemctl is-enabled -q irl-relay-guard docker'
useradd -m -G docker deploy && echo 'deploy ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/deploy && chmod 440 /etc/sudoers.d/deploy
chown -R deploy:deploy . && chmod 750 .

echo '── 填 .env，裝起來'
said=$(me ./ctl init 2>&1)
ok '第一次 init 只建立 .env，權限是 600' eval '[[ $said = *建立了* ]] && [ "$(stat -c %a:%U .env)" = 600:deploy ] && [ ! -e data ] || { echo "$said"; ls -la; false; }'
said=$(me ./ctl init 2>&1)
ok '沒填網域，不往下做' eval '[[ $said = *網域還是範例* ]] && [ ! -e data ]'
ok '沒貼 token，不往下做' eval '[[ $(me ./ctl up 2>&1) = *"./ctl token"* ]]'
paste() { { sleep 3; echo "$1"; sleep 2; } | me script -qec './ctl token' /dev/null; }      # 用假的終端機貼上去
fake=$(printf '{"a":"only","t":"for","s":"this test"}' | base64 -w0) said=$(paste "sudo cloudflared service install $fake")
ok 'ctl token：整行指令貼上也可以，不會顯示，權限不變' eval '[[ $said = *存好了* && $said != *"$fake"* ]] && grep -qx "TUNNEL_TOKEN=$fake" .env && [ "$(stat -c %a:%U .env)" = 600:deploy ] || { echo "${said//$fake/＜顯示出來了＞}"; stat -c %a:%U .env; false; }'
ok 'ctl token：貼錯了，不會改' eval '! paste hello >/dev/null && grep -qx "TUNNEL_TOKEN=$fake" .env'
apt-get install -yq --no-install-recommends age >/dev/null 2>&1 && age-keygen -o /tmp/age.key 2>/dev/null
sed -i -e 's/example\.com/irl.test/' -e 's/^COMPOSE_PROFILES=.*/COMPOSE_PROFILES=/' -e 's/^TUNNEL_TOKEN=.*/TUNNEL_TOKEN=/' -e "s/^WAN_IF=.*/WAN_IF=$wan/" -e 's/^PROD_MTX=.*/PROD_MTX=/' \
	-e "s/^AGE_RECIPIENT=.*/AGE_RECIPIENT=$(age-keygen -y /tmp/age.key)/" -e 's/^TURNSTILE_SITE_KEY=.*/TURNSTILE_SITE_KEY=1x00000000000000000000AA/' .env
[ "${PINNED:-}" = 1 ] || echo 'APP_IMAGE=irl-relay-app:dev' >> .env
build
ok 'init 和 up' eval 'me ./ctl init 2>&1 && me ./ctl up 2>&1'
ok '全部正常' healthy
[ $bad = 0 ] || exit 1
echo "   從沒有 Docker 到全部正常：$((SECONDS - t)) 秒"
ok '秘密和資料只有容器讀得到' eval '[ "$(stat -c %a:%u secrets secrets/dash.key data data/db | sort -u | tr "\n" " ")" = "600:10001 700:10001 " ] && ! me cat secrets/dash.key 2>/dev/null'
key=$(cat secrets/dash.key)
ok 'ctl key 印得出主金鑰，不是終端機就不印' eval '[[ $(me script -qec "./ctl key" /dev/null) = *"$key"* ]] && [[ $(me ./ctl key 2>&1) != *"$key"* ]]'

echo '── 登入頁的驗證。用的是 Cloudflare 給大家測試的金鑰'
secret() { { sleep 3; echo "$1"; sleep 8; } | me script -qec './ctl turnstile' /dev/null; }
door() { docker compose exec -T app python -c "import http.client as h; c = h.HTTPConnection('127.0.0.1', 8000); c.request('GET', '/api/me', headers={'Host': 'live.irl.test'}); print(c.getresponse().read().decode())"; }
asks() { door | grep -q 1x00000000000000000000AA; }
opened() { door | grep -q '"open"'; }
right=1x0000000000000000000000000000000AA
ok '還沒貼 Secret Key：登入頁沒有驗證，也不能開放註冊' eval '! asks && [[ $(me ./ctl join on 2>&1) = *沒有改任何東西* ]]'
ok '貼成 Site Key、貼錯的：說得出來，沒有存' eval '[[ $(secret 1x00000000000000000000AA) = *"這是 Site Key"* && $(secret 3x0000000000000000000000000000000AA) = *不認得* ]] && [ ! -e secrets/turnstile.key ]'
said=$(secret $right)
ok '貼對的：不會顯示，只有容器讀得到，馬上生效' eval '[[ $said = *存好了* && $said != *$right* ]] && [ "$(stat -c %a:%u secrets/turnstile.key)" = 600:10001 ] && asks || { echo "$said"; false; }'
ok '還不能寄信，所以還不能開放註冊' eval '[[ $(me ./ctl join on 2>&1) = *沒有改任何東西* ]] && ! opened'

echo '── 寄驗證碼的信箱。伺服器是替身，跟中繼站在同一個網路'
paper() { { sleep 3; echo "$1"; sleep 8; } | me script -qec './ctl mail' /dev/null; }
token='FAKE mail token 42' kept=FAKEmailtoken42      # 假的。gitleaks:allow
ok '還沒填 MAIL_HOST：說得出來' eval '[[ $(paper $kept) = *MAIL_HOST* ]] && [ ! -e secrets/mail.key ]'
mkdir -m 777 /tmp/post
docker run -d --name post --network irl-relay_edge -v "$PWD/tests/unit:/t:ro" -v /tmp/post:/out "$(docker compose config --images | grep irl-relay-app | head -n 1)" \
	python /t/post.py post live@irl.test $kept /out/ca.pem >/dev/null
for _ in $(seq 20); do docker logs post 2>&1 | grep -q ready && break; sleep 1; done
printf 'services: {app: {environment: {SSL_CERT_FILE: /post/ca.pem}, volumes: ["/tmp/post:/post:ro"]}}\n' > /tmp/post.yml      # 讓 app 認得替身的憑證
sed -i -e 's/^MAIL_HOST=.*/MAIL_HOST=post/' -e 's/^MAIL_FROM=.*/MAIL_FROM=live@irl.test/' -e 's/^MAIL_REPLY=.*/MAIL_REPLY=support@irl.test/' .env
export COMPOSE_FILE=$PWD/compose.yml:/tmp/post.yml; me ./ctl up >/dev/null 2>&1
ok '貼錯的：說得出來，沒有存' eval '[[ $(paper WRONGtoken) = *不接受這個權杖* ]] && [ ! -e secrets/mail.key ]'
said=$(paper "$token")
ok '貼對的：不會顯示，只有容器讀得到，也收到了測試信' eval '[[ $said = *存好了* && $said != *"$token"* && $said != *$kept* ]] && [ "$(cat secrets/mail.key)" = $kept ] && [ "$(stat -c %a:%u secrets/mail.key)" = 600:10001 ] &&
	docker logs post 2>&1 | grep -qx "support@irl.test IRL 中繼站：測試信" || { echo "$said"; docker logs post; false; }'
ok '兩樣都有了，才能開放註冊，也關得掉' eval 'me ./ctl join on && opened && me ./ctl join off && ! opened'
ok '關掉寄信，就又不能開放了' eval 'me ./ctl mail off && [ ! -e secrets/mail.key ] && [[ $(me ./ctl join on 2>&1) = *沒有改任何東西* ]]'
unset COMPOSE_FILE; docker rm -f post >/dev/null
sed -i 's/^MAIL_\(.*\)=.*/MAIL_\1=/' .env; me ./ctl up >/dev/null 2>&1
ok '拿掉替身之後，一切照常' healthy

echo '── 換一把、關掉登入頁的驗證'
ok '換一把也可以' eval '[[ $(secret 2x0000000000000000000000000000000AA) = *存好了* && $(cat secrets/turnstile.key) = 2x* ]]'
ok '關得掉' eval 'me ./ctl turnstile off && [ ! -e secrets/turnstile.key ] && ! asks'
link=$(me ./ctl invite 小明 | grep -o 'https://live.irl.test/i#[A-Za-z0-9_-]*')
ok '產生得出邀請連結' [ -n "$link" ]

echo '── 規則擋著的時候，從容器裡連真的 Twitch、天氣和地名'
twitch=ingest.global-contribute.live-video.net
ok 'MediaMTX 的映像認得 Twitch 的憑證' eval 'docker compose exec -T mediamtx cat /etc/ssl/certs/ca-certificates.crt > /tmp/ca.pem &&
	{ openssl s_client -connect $twitch:443 -servername $twitch -verify_hostname $twitch -CAfile /tmp/ca.pem -no-CApath -no-CAstore -verify_return_error </dev/null >/tmp/tls.log 2>&1 || { tail -n 20 /tmp/tls.log; false; }; }'
ok 'app 連得到，內容也看得懂' eval 'docker compose exec -T app python - < tests/services.py'

python3 -m http.server 8099 >/dev/null 2>&1 & server=$!      # 主機上至少要有一個連得到的，才比得出來
sleep 2
ok 'ctl check：中繼站的容器連不到這台主機' me ./ctl check
kill $server

echo '── 借一條臨時的 Cloudflare Tunnel，從外面繞回來'
borrow() { # 用 compose.yml 的 tunnel，同一個映像、同樣的限制。借不到就等一下再試：同一個 IP 借太多次會被拒絕
	local i up
	for i in 1 2 3; do
		host='' up=''
		docker rm -f quick >/dev/null 2>&1
		docker compose run -d --no-deps --use-aliases --name quick tunnel tunnel --no-autoupdate --url http://app:8000 >/dev/null 2>&1
		for _ in $(seq 30); do
			host=$(docker logs quick 2>&1 | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' | grep -v '//api\.' | head -n 1) && docker logs quick 2>&1 | grep -q 'Registered tunnel connection' && up=1 && break
			sleep 1
		done
		# 網址剛發下來時，DNS 可能還查不到。太早問的話，「沒有這個名字」會被記住一陣子，所以先等一下。一直查不到就換一條
		if [ -n "$up" ]; then
			sleep 5
			for _ in $(seq 10); do
				getent ahostsv4 "${host#https://}" >/dev/null && return
				sleep 3
			done
		fi
		sleep $((i * 20))
	done
	docker logs quick 2>&1 | tail -n 5
	return 1
}
if borrow; then
	echo "   連上了：$(docker logs quick 2>&1 | grep -o 'protocol=[a-z0-9]*' | sort -u | tr '\n' ' ')"
	sed -i "s/^LIVE_HOST=.*/LIVE_HOST=${host#https://}/" .env
	head -c 2000000 /dev/urandom > data/tiles/taiwan.pmtiles && chown 10001:10001 data/tiles/taiwan.pmtiles
	me ./ctl up >/dev/null 2>&1
	link=$(me ./ctl invite 小雲 | grep -o '/i#[A-Za-z0-9_-]*')
	ok '經過真的 Cloudflare，都跟程式想的一樣' eval 'docker compose exec -T app python - "${link#*#}" < tests/cloudflare.py'
	card=$(grep -o '/conf/cards/[0-9a-f]*\.mp4' data/mtx/mediamtx.yml)
	ok '換上的圖片寫進設定檔了' [ -n "$card" ]
	rm data/tiles/taiwan.pmtiles && sed -i 's/^LIVE_HOST=.*/LIVE_HOST=live.irl.test/' .env && me ./ctl up >/dev/null 2>&1
else
	echo '   － 借不到，這一項這次沒有測'
	echo '沒有測到：真的 Cloudflare Tunnel（借不到臨時的）' >> "$NOTES"
fi
docker rm -f quick >/dev/null 2>&1

echo '── 重開 Docker'
before=$(started)
systemctl restart docker
ok '自己起來，而且真的重開過' eval 'healthy && [ "$(started)" != "$before" ]'

echo '── 模擬重開機：規則不見，再照開機的順序來'
systemctl stop docker.socket docker && nft destroy table inet irl_relay && systemctl stop irl-relay-guard
ok '規則真的不見了' eval '! loaded'
systemctl start irl-relay-guard && systemctl start docker
ok '規則先載入，容器自己起來' eval 'loaded && healthy && docker compose exec -T cards test -p /work/ask'

echo '── 備份拉回家'
name=$(me ./ctl backup | tail -n 1) home=/tmp/home
[ -s "backups/$name" ] && [ -n "$name" ] || { echo '   ✗ 做不出備份'; exit 1; }
mkdir -p /tmp/bin $home && printf '#!/bin/sh\nshift 2\nexec runuser -u deploy -- sh -c "$*"\n' > /tmp/bin/ssh && chmod 755 /tmp/bin/ssh      # 用本機的那個帳號代表 ssh vps
pull() { PATH=/tmp/bin:$PATH tools/pull.sh vps $home; }
sed -i 's/^TUNNEL_TOKEN=.*/TUNNEL_TOKEN=notforhome/' .env
ok '拿到的跟 VPS 上的一樣' eval 'pull && cmp "$home/$name" "backups/$name"'
ok '換機器要用的設定也拿到了，只少了 token' eval '[ "$(stat -c %a $home/env.txt)" = 600 ] && ! grep -q notforhome $home/env.txt && cmp $home/env.txt <(sed "s/^TUNNEL_TOKEN=.*/TUNNEL_TOKEN=/" .env)'
sed -i 's/^TUNNEL_TOKEN=.*/TUNNEL_TOKEN=/' .env
for i in $(seq 1 100); do touch "$home/irl-relay-$(TZ=Asia/Taipei date -d "-$i days" +%Y%m%d)-040000.tar.gz.age"; done
touch $home/別人的檔案
ok '最近 14 份，再加 8 週各一份，別的檔案不碰' eval 'pull && [ "$(ls $home/*.age | wc -l)" = 22 ] && [ -e $home/別人的檔案 ]'
rm $home/*.age && touch "$home/irl-relay-$(TZ=Asia/Taipei date -d '-3 days' +%Y%m%d)-040000.tar.gz.age" && mv "backups/$name" /tmp/
ok '三天沒有新的備份，就說得出來' eval '[[ $(pull 2>&1; echo "結束碼 $?") = *超過兩天了*"結束碼 1" ]]'
mv "/tmp/$name" backups/

echo '── 刪光、還原'
echo irl-relay | me ./ctl wipe >/dev/null 2>&1
ok '刪光了，備份還在，而且這個帳號拿得到' eval '[ ! -e data ] && [ ! -e secrets ] && ! loaded && me test -r "backups/$name"'
build
me ./ctl init >/dev/null 2>&1 && echo "$key" > secrets/dash.key
ok '還原' eval 'age -d -i /tmp/age.key "backups/$name" | me ./ctl restore - 2>&1 && healthy'
ok '使用者還在' eval '[[ $(docker compose exec -T app python -c "import sqlite3; print(sqlite3.connect(\"/db/core.db\").execute(\"SELECT nick FROM users\").fetchall())") = *小明* ]]'
[ -z "${card:-}" ] || ok '自己的「馬上回來」圖片也還在，MediaMTX 讀得到' eval 'grep -q "$card" data/mtx/mediamtx.yml && docker compose exec -T mediamtx test -s "$card"'
me ./ctl down >/dev/null 2>&1
exit $bad

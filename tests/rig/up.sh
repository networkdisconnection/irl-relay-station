#!/usr/bin/env bash
# 架一台「假的正式 VPS」。用 network namespace 隔開，不會動到這台機器本來的網路和 Docker。
# 只在 GitHub Actions 或可以丟掉的 Linux 上跑，不要在有別的服務的機器上跑。
#
#   vps   正式 VPS：真的防火牆檔案、收站長自己直播的 MediaMTX、Caddy、cloudflared 的位置
#   ext   網際網路：手機、Twitch 和 DNS 的替身
#   pc    WireGuard 對面的 PC
#   home  Mesh 對面的家裡。Mesh 還會導走幾段公網位址，這裡用 203.0.113.0/24 代表
#
# 要先設定 REPO＝公開的 irl-srt-stack 放在哪裡（正式環境的防火牆檔案從那裡拿），並建好 irl-relay-app:dev
set -euo pipefail
cd "$(dirname "$0")"
: "${REPO:?要設定 REPO，指到公開的 irl-srt-stack}"
W=${WORK:-/tmp/irl-rig}
[ "$(id -u)" = 0 ] || { echo '要用 root 執行'; exit 1; }
[ ! -e /var/run/netns/vps ] || { echo '已經架好了。要重來就先跑 down.sh'; exit 1; }
mkdir -p "$W" media
: > "$W/pids"
bg() { # <namespace> <指令…>：在背景跑，down.sh 會收掉
	nohup nsenter "--net=/var/run/netns/$1" "${@:2}" >> "$W/$1.log" 2>&1 &
	echo $! >> "$W/pids"
}

# ── 網路 ──
for n in vps ext pc home; do ip netns add $n; ip -n $n link set lo up; done
link() { # <vps 的網卡> <對面> <vps 的位址> <對面的位址>
	ip link add "$1" netns vps type veth peer name eth0 netns "$2"
	ip -n vps addr add "$3/24" dev "$1"; ip -n vps link set "$1" up
	ip -n "$2" addr add "$4/24" dev eth0; ip -n "$2" link set eth0 up
	ip -n "$2" route add default via "$3"
}
link pub0 ext 198.51.100.1 198.51.100.77
ip -n vps link set pub0 mtu 1472                 # 跟正式的 VPS 一樣。外面還是照 1500 送，太大的到不了，也沒有人會說
nsenter --net=/var/run/netns/ext ethtool -K eth0 tso off gso off >/dev/null
link wg0 pc 10.99.0.1 10.99.0.2
link mesh0 home 100.96.0.1 100.96.0.5
ip -n ext addr add 1.1.1.1/32 dev lo; ip -n ext addr add 8.8.8.8/32 dev lo
ip -n home addr add 192.168.50.10/32 dev lo
ip -n home addr add 203.0.113.9/32 dev lo
for net in 192.168.50.0/24 203.0.113.0/24; do ip -n vps route add $net via 100.96.0.5 table 65743; done
ip -n vps rule add not fwmark 0x100cf table 65743 pref 32765
nsenter --net=/var/run/netns/vps sysctl -qw net.ipv4.ip_forward=1

# ── 另一個 Docker，跑在 vps 裡。跟正式的 VPS 同一版 ──
curl -fsSL --retry 3 --speed-limit 20000 --speed-time 20 -o "$W/docker.tgz" https://download.docker.com/linux/static/stable/x86_64/docker-29.10.2.tgz
mkdir -p "$W/client/cli-plugins"
curl -fsSL --retry 3 --speed-limit 20000 --speed-time 20 -o "$W/client/cli-plugins/docker-compose" https://github.com/docker/compose/releases/download/v5.8.1/docker-compose-linux-x86_64
sha256sum -c --quiet <<Y
6813af07af22b513006ef8c5a06ce9de8e19342274fdd300999ebd11ef5501d9  $W/docker.tgz
cf2713394ca63900da5d00e0be12045634cea93a504e1ab2f2ae24eed7f2d359  $W/client/cli-plugins/docker-compose
Y
tar xzf "$W/docker.tgz" -C "$W"; chmod +x "$W/client/cli-plugins/docker-compose"
printf 'nameserver 1.1.1.1\nnameserver 8.8.8.8\n' > "$W/resolv.conf"
cat > "$W/dockerd.sh" <<Y
mount -t tmpfs tmpfs /run/containerd          # 看不到這台機器本來的 containerd，dockerd 才會自己開一個
mount --bind "$W/resolv.conf" "\$(readlink -f /etc/resolv.conf)"
exec dockerd --data-root "$W/data" --exec-root "$W/exec" -p "$W/dockerd.pid" --host "unix://$W/docker.sock"
Y
nohup nsenter --net=/var/run/netns/vps unshare -m --propagation slave env "PATH=$W/docker:$PATH" bash "$W/dockerd.sh" > "$W/dockerd.log" 2>&1 &
export PATH=$W/docker:$PATH
outer() { env -u DOCKER_HOST -u DOCKER_CONFIG docker "$@"; }
export DOCKER_HOST=unix://$W/docker.sock DOCKER_CONFIG=$W/client
for _ in $(seq 120); do docker info >/dev/null 2>&1 && break; sleep .5; done
docker info -f 'Docker {{.ServerVersion}}，{{.Driver}}'; docker compose version

# ── 映像。只有這時候通外面，拉完就把這條路拆掉 ──
ip link add up0 netns vps type veth peer name irl-up
ip addr add 172.30.255.1/30 dev irl-up; ip link set irl-up up
ip -n vps addr add 172.30.255.2/30 dev up0; ip -n vps link set up0 up
ip -n vps route add default via 172.30.255.1
sysctl -qw net.ipv4.ip_forward=1
iptables -t nat -A POSTROUTING -s 172.30.255.2 -j MASQUERADE
iptables -I FORWARD -i irl-up -j ACCEPT
iptables -I FORWARD -o irl-up -j ACCEPT
PROD=bluenviron/mediamtx:1.23.0@sha256:f4834aaaae8fc4ddd120c19e2355d970a3d261202a9050c4fa69e56c55ef8b4a      # 跟正式環境同一版（12/24 升級的）
CADDY=$(sed -n 's/^ *image: \(caddy:.*\)/\1/p' ../../compose.yml)
for i in $(sed -n 's/^ *image: \([^$* ]*\)$/\1/p' ../../compose.yml) $PROD; do docker pull -q "$i"; done
ip link del irl-up
iptables -t nat -D POSTROUTING -s 172.30.255.2 -j MASQUERADE
iptables -D FORWARD -i irl-up -j ACCEPT
iptables -D FORWARD -o irl-up -j ACCEPT
ip -n vps route add default via 198.51.100.77
outer tag irl-relay-app:dev stand-in; outer save stand-in | docker load -q
if [ "${PINNED:-}" = 1 ]; then             # 正式環境會從 GitHub 拿釘好的映像，這裡用本機的一個 repo 代表 GitHub
	b=image/$(sed -n 's/.*irl-relay-app@sha256:\([0-9a-f]\{12\}\).*/\1/p' ../../compose.yml)
	git init -q --bare --object-format=sha256 "$W/github.git"
	git push -q "$W/github.git" "refs/remotes/origin/$b:refs/heads/$b"
	git remote add origin "$W/github.git"
else
	outer save irl-relay-app:dev | docker load -q
fi

# ── 正式環境的防火牆：公開 repo 的檔案原封不動，只換國家清單，再加上冷備援的 WireGuard ──
printf 'define ALLOW_COUNTRY_V4 = { 198.51.100.0/24 }\n' > "$W/country-v4.nft"
sed "s#/etc/ssh-allowlist/country-v4.nft#$W/country-v4.nft#" "$REPO/vps/firewall/ssh-allowlist.nft" > "$W/ssh.nft"
python3 -I - "$REPO/vps/firewall/host-firewall.nft" "$W/host.nft" <<'Y'
import sys
text, mark = open(sys.argv[1]).read(), '\t\tudp sport 67'
assert text.count(mark) == 1
open(sys.argv[2], 'w').write(text.replace(mark, '\t\tudp dport 51820 counter accept comment "WireGuard"\n' + mark))
Y
for f in "$W/host.nft" "$W/ssh.nft" stand-in/standby.nft; do nsenter --net=/var/run/netns/vps nft -f "$f"; done

# ── 正式環境的服務 ──
docker network create prod_proxy_net >/dev/null
docker run -d --name prod-mediamtx --network host -v "$PWD/stand-in:/c:ro" "$PROD" /c/production.yml >/dev/null
docker run -d --name prod-caddy --network host -v "$PWD/stand-in/Caddyfile:/etc/caddy/Caddyfile:ro" "$CADDY" >/dev/null
docker run -d --name prod-cloudflared --network prod_proxy_net stand-in python -m http.server 9000 >/dev/null
bg vps python3 -I listen.py 0.0.0.0:22 0.0.0.0:5001
bg pc python3 -I listen.py 10.99.0.2:3389
bg home python3 -I listen.py 192.168.50.10:25774 192.168.50.10:8096 100.96.0.5:22 203.0.113.9:443

# ── 網際網路：DNS、收 RTMPS 的 Twitch、幾個不該連得到的埠 ──
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 2 -subj /CN=ingest.irl.test \
	-addext 'subjectAltName=DNS:ingest.irl.test' -keyout "$W/twitch.key" -out "$W/twitch.crt" 2>/dev/null
chmod 644 "$W/twitch.crt"
c=$(docker create "$(sed -n 's/^ *image: \(bluenviron.*\)/\1/p' ../../compose.yml)"); docker cp -q "$c:/mediamtx" "$W/mediamtx"; docker rm "$c" >/dev/null
sed "s#@@W@@#$W#" stand-in/twitch.yml > "$W/twitch.yml"
bg ext dnsmasq -k -C /dev/null --pid-file= -p 53 --listen-address=1.1.1.1,8.8.8.8 --bind-interfaces --no-resolv --no-hosts --address=/irl.test/198.51.100.77 --address=/#/
bg ext "$W/mediamtx" "$W/twitch.yml"
bg ext python3 -I listen.py 198.51.100.77:22 198.51.100.77:25 198.51.100.77:80 198.51.100.77:587 198.51.100.77:7844:300000

# ── 測試影片、站長自己的直播 ──
[ -s media/big.ts ] || ./media.sh
bg ext ffmpeg -hide_banner -loglevel error -re -stream_loop -1 -i media/stereo.ts -c copy -f mpegts 'srt://198.51.100.1:8890?streamid=publish:irl&pkt_size=1316'
for _ in $(seq 40); do nsenter --net=/var/run/netns/vps curl -s http://127.0.0.1:9997/v3/paths/get/irl | grep -q '"ready": *true' && break; sleep .25; done
echo '架好了，站長自己的直播正在播'

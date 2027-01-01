#!/usr/bin/env bash
# 把一台全新的機器準備好：裝 Docker、nftables 和開機服務。只給「換一台機器」用，見 docs/setup.md。
# 不要在已經有別的服務的機器上跑：它會動到 Docker。
set -euo pipefail
cd -- "$(dirname -- "$(readlink -f -- "$0")")"
die() { printf '%s\n' "$*" >&2; exit 1; }
say() { printf '── %s\n' "$*"; }

[ "$(id -u)" = 0 ] || die '要用 root 執行'
[ "$PWD" = /opt/irl-relay ] || die '程式要放在 /opt/irl-relay'
[ "$(uname -m)" = x86_64 ] || die '映像只有 x86_64 的'
. /etc/os-release
here="$ID ${VERSION_ID:-}"
case ${here%%.*} in 'ubuntu '2[4-9]|'debian '1[3-9]) ;; *) die "只支援 Ubuntu 24.04、Debian 13 或更新的版本，這台是 $here。更舊的 nftables 讀不懂隔離規則" ;; esac
if command -v docker >/dev/null && [ -n "$(docker ps -aq 2>/dev/null)" ]; then die '這台已經有別的容器，不動它'; fi

say '套件'
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -yq --no-install-recommends ca-certificates curl nftables
if ! command -v docker >/dev/null; then
	install -d -m 755 /etc/apt/keyrings
	curl -fsSL "https://download.docker.com/linux/$ID/gpg" -o /etc/apt/keyrings/docker.asc
	printf 'deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/%s %s stable\n' "$ID" "$VERSION_CODENAME" > /etc/apt/sources.list.d/docker.list
	apt-get update -q
	apt-get install -yq --no-install-recommends docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi

say '開機服務'
wan=$(ip -o route get 1.1.1.1 | sed -n 's/.* dev \([^ ]*\).*/\1/p')
install -m 644 guard/irl-relay-guard.service /etc/systemd/system/
if [ "$wan" != eth0 ]; then
	mkdir -p /etc/systemd/system/irl-relay-guard.service.d
	printf '[Service]\nExecStart=\nExecStart=/usr/sbin/nft -D WAN=%s -f /opt/irl-relay/guard/guard.nft\n' "$wan" > /etc/systemd/system/irl-relay-guard.service.d/wan.conf
fi
systemctl daemon-reload
systemctl enable --now irl-relay-guard

if [ -z "$(sed -n 's/^ *image: .*irl-relay-app@sha256.*/x/p' compose.yml)" ]; then
	say '這個版本還沒有做好的映像，在這台建'
	docker build -q -t irl-relay-app:dev app
fi

! sshd -T 2>/dev/null | grep -qi '^passwordauthentication yes' || echo '提醒：這台的 SSH 還可以用密碼登入，關掉它比較安全。'
say "好了。.env 的 WAN_IF 填 $wan。接著照 docs/setup.md 的「換一台機器」第 4 步"

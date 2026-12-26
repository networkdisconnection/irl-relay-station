#!/bin/sh
# 從容器裡面確認隔離規則有沒有生效。
#   有載入：連主機的 9 號埠會馬上收到「不准」（guard.nft 特地寫的），而且連不到主機的 SSH。
#   沒載入：9 號埠是拒絕或沒有回應。
# 參數 stop：沒生效就結束這個容器（healthcheck 用）。重新啟動時 run.sh 會再檢查，過了才會跑。
isolated() {
	gw=$(ip route | awk '$1 == "default" { print $3; exit }')
	[ -n "$gw" ] || return 1
	nc -v -w 3 "$gw" 9 </dev/null 2>&1 | grep -qi unreachable || return 1      # 不加 -v 不會印原因
	! nc -z -w 3 "$gw" 22 </dev/null 2>/dev/null
}
isolated && exit 0
sleep 1
isolated && exit 0
echo "隔離規則沒有生效"
[ "${1:-}" = stop ] && kill -TERM 1
exit 1

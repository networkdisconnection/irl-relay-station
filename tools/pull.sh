#!/usr/bin/env bash
# 在家裡跑，每天一次：把 VPS 上加密的備份拉回來，內容跟那邊一樣才留下。換一台機器時要用的設定（.env）也存一份，叫 env.txt。
# 最近 14 份都留著，更早的每週留一份，留 8 週。最新的一份超過兩天就以 1 結束，讓排程去通知。
# 用法：tools/pull.sh <ssh 名稱> <放備份的資料夾>
set -euo pipefail
export TZ=Asia/Taipei LC_ALL=C      # 檔名裡的時間是台灣時間
umask 077
from=${1:?要給 ssh 名稱，例如 vps} to=${2:?要給放備份的資料夾} there=/opt/irl-relay
name='irl-relay-[0-9]{8}-[0-9]{6}\.tar\.gz\.age'
mkdir -p "$to"
cd "$to"

while read -r sum f; do
	[[ $f =~ ^$name$ ]] && [ ! -e "$f" ] || continue
	ssh -n "$from" "cat $there/backups/$f" > .part || true
	if [ "$(sha256sum < .part)" = "$sum  -" ]; then mv .part "$f"; echo "拿到 $f"; else echo "$f 傳壞了，下次再拿" >&2; fi
done < <(ssh -n "$from" "cd $there/backups && sha256sum irl-relay-*.age")
# Tunnel 的 token 在 VPS 那邊就先去掉，不會傳過來。沒拿到的話，留著原本那一份
if ssh -n "$from" "sed 's/^TUNNEL_TOKEN=.*/TUNNEL_TOKEN=/' $there/.env" > .part && grep -q '^LIVE_HOST=.' .part; then mv .part env.txt; else echo '沒有拿到設定（.env）' >&2; fi
rm -f .part

mapfile -t all < <(find . -maxdepth 1 -type f -printf '%f\n' | grep -xE "$name" | sort -r)
last='' weeks=0
for f in "${all[@]:14}"; do
	week=$(date -d "${f:10:8}" +%G-%V)
	if [ "$week" != "$last" ] && [ $((weeks += 1)) -le 8 ]; then last=$week; else rm -- "$f"; fi
done

new=${all[0]:-}
[ -n "$new" ] && [ $(($(date +%s) - $(date -d "${new:10:8} ${new:19:2}:${new:21:2}" +%s))) -lt 172800 ] || { echo "最新的備份是「$new」，超過兩天了" >&2; exit 1; }

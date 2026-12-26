#!/bin/sh
# 連連看：印出連得到的 <位址:埠>，最後印出試了幾個。ctl check 會把它送進中繼站的容器裡面跑。
# 一次最多 20 個，因為容器能開的程序有上限。
n=0
for spot; do
	(nc -z -w 3 "${spot%:*}" "${spot##*:}" </dev/null >/dev/null 2>&1 && echo "$spot") &
	n=$((n + 1))
	[ $((n % 20)) != 0 ] || wait
done
wait
echo "試了 $n 個"

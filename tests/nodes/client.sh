#!/usr/bin/env bash
# 一支手機或一台 OBS：斷線後等 5 秒重連，每次重連都重新查網域。
# 參數：phone 或 obs、頻道、自己的 DNS、影片、收到資料的時間寫在哪裡
who=$1 channel=$2 dns=$3 video=$4 log=$5
host=$channel.in.irl.test:8891 options='latency=500000&timeout=5000000&connect_timeout=3000'
printf 'nameserver %s\noptions timeout:1 attempts:2\n' "$dns" > "$log.conf"
mount --bind "$log.conf" /etc/resolv.conf          # 只有自己看得到（unshare -m）
while :; do
	if [ "$who" = phone ]; then
		ffmpeg -nostdin -hide_banner -loglevel quiet -re -stream_loop -1 -i "$video" -c copy -f mpegts "srt://$host?streamid=publish:live/$channel&pkt_size=1316&$options"
	else
		ffmpeg -nostdin -hide_banner -loglevel quiet -i "srt://$host?streamid=read:live/$channel&$options" -c copy -f mpegts pipe:1 | python3 -I -c '
import sys, time
with open(sys.argv[1], "a") as f:
    while sys.stdin.buffer.read1(65536):
        print(f"{time.time():.2f}", file=f, flush=True)' "$log"
	fi
	sleep 5
done

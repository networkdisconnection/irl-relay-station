#!/bin/sh
# live/<頻道>（手機的畫面）或 prog/<頻道>（電腦的 OBS 送回來的）→ out/<頻道>：影像不動，聲音轉成 48 kHz 立體聲 AAC。
# 由 MediaMTX 的 runOnAvailable 啟動。
#
# out 一次只准一個程式寫。輪到誰，寫在設定檔的「# on <寫入帳號>」那一行（app/relay/mtx.py）；沒輪到的在這裡等，不用一直重試。
# 輪到的那個接上時，會把前一個擠掉，中間不會斷。
#
# 5 秒沒有資料就結束這一次：out 沒有人推，觀眾馬上看到離線卡；手機的連線不受影響，資料回來就接上。
# out 只收 H.264。手機送 H.265 時（搭配 OBS 才可以），每次一接上就會被拒絕。連續三次之後改成 15 秒才試一次：
# 手機要重新連線才會換格式，那時候 MediaMTX 會重新啟動這一支，所以不會比較慢。
#
# 中間的傳法一定要用 SRT。用 RTSP 的話，聲音和畫面會差 40 到 400 毫秒。
# ffmpeg 的錯誤訊息會印出整條網址，裡面有內部的密碼，所以一律不印。
#
# 參數：從哪裡讀、讀取帳號、寫入帳號、內部密碼、讀取用的 passphrase
from=$1 reader=$2 writer=$3 pass=$4 phrase=$5
srt=srt://127.0.0.1:8890
job='' short=0
trap 'kill $job 2>/dev/null; exit 0' INT TERM
while :; do
	if grep -qxF "# on $writer" /conf/mediamtx.yml; then
		read -r began _ </proc/uptime
		ffmpeg -nostdin -hide_banner -loglevel quiet -analyzeduration 1000000 \
			-i "$srt?streamid=read:$from:$reader:$pass&passphrase=$phrase&latency=20000&timeout=5000000" \
			-map 0:v:0 -map 0:a:0 -c:v copy -af aresample=async=1000 -c:a aac -ar 48000 -ac 2 -b:a 128k \
			-muxdelay 0 -muxpreload 0 -flush_packets 1 \
			-f mpegts "$srt?streamid=publish:out/${from#*/}:$writer:$pass&pkt_size=1316&latency=20000" &
		job=$!
		wait $job
		read -r ended _ </proc/uptime
		if [ $((${ended%.*} - ${began%.*})) -lt 4 ]; then short=$((short + 1)); else short=0; fi
	fi
	if [ $short -lt 3 ]; then sleep 0.5 & else sleep 15 & fi
	job=$!
	wait $job
done

#!/usr/bin/env bash
# 做離線卡：手機沒有畫面時，觀眾看到的「馬上回來」。橫的、直的各一張，5 秒，樣子跟浮層的整頁畫面一樣。
# 格式要跟手機送來的一樣才接得起來：H.264、30 fps，聲音是 48 kHz 立體聲 AAC（沒有聲音）。
# 要有 ffmpeg 和 fonts-noto-cjk。改了這裡，GitHub Actions 會自己重做一次，結果在 ci-log/cards 分支。
# 用法：cards/make.sh <放在哪裡>
set -euo pipefail
out=${1:?要給一個資料夾}
here=$(dirname "$0")
font='Noto Sans CJK TC:style=Bold'
[[ $(fc-match "$font" family) = *'Noto Sans CJK TC'* ]] || { echo "沒有這個字型：$font"; exit 1; }      # 找不到時 ffmpeg 不會說，只會畫出方框
mkdir -p "$out"

card() { # <檔名> <寬> <高> <字的大小>
	local color="s=$2x$3:r=30:d=5,format=yuv420p"
	python3 -I "$here/rings.py" "$2" "$3" | ffmpeg -hide_banner -loglevel error -y \
		-f rawvideo -pix_fmt gray -s "$2x$3" -r 30 -i - -f lavfi -i anullsrc=r=48000:cl=stereo \
		-filter_complex "color=c=0x38D9A2:${color}[line]; [line][0:v]alphamerge[ring]; color=c=0x080A0E:${color}[back]; [back][ring]overlay,
			drawtext=fontfile='${font/:/\\:}':text='馬上回來':fontsize=$4:fontcolor=0xF2F5F8:x=(w-tw)/2:y=(h-th)/2,format=yuv420p[v]" \
		-map '[v]' -map 1:a -t 5 \
		-c:v libx264 -preset veryslow -crf 20 -profile:v high -level:v 4.0 -g 60 -keyint_min 60 -sc_threshold 0 -bf 0 \
		-c:a aac -b:a 128k -movflags +faststart "$out/offline-$1.mp4"
}
card landscape 1920 1080 124
card portrait 1080 1920 132

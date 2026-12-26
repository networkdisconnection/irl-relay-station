#!/usr/bin/env bash
# 測試影片：stereo＝立體聲（像 Pocket 4），mono＝單聲道（像手機麥克風），sync＝每秒閃白加嗶聲（量影音同步），big＝1080p（量 CPU），
# gray＝一片灰，兩秒一個關鍵格（看得出 OBS 裡是手機的畫面、浮層還是全黑），blue＝一片藍（代表 OBS 送回來的畫面），
# hevc＝一片灰，但是用 H.265，sixty＝每秒 60 格的 1080p
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p media
make() { ffmpeg -hide_banner -loglevel error -y "$@"; }
small=(-c:v libx264 -preset ultrafast -tune zerolatency -g 30 -bf 0 -b:v 900k -pix_fmt yuv420p -c:a aac -b:a 96k -muxdelay 0 -muxpreload 0 -f mpegts)
cbr() { printf '%s\n' -c:v libx264 -preset ultrafast -tune zerolatency -bf 0 -b:v "$1" -maxrate "$1" -bufsize "$1" -x264-params nal-hrd=cbr -pix_fmt yuv420p; }
mapfile -t slow < <(cbr 1200k)
mapfile -t fast < <(cbr 6500k)
mapfile -t flat < <(cbr 2500k)
mapfile -t smooth < <(cbr 6000k)
make -f lavfi -i testsrc2=size=640x360:rate=30 -f lavfi -i sine=r=48000:f=440 -t 60 -ac 2 "${small[@]}" media/stereo.ts
make -f lavfi -i testsrc2=size=640x360:rate=30 -f lavfi -i sine=r=48000:f=660 -t 60 -ac 1 "${small[@]}" media/mono.ts
make -f lavfi -i "color=black:s=640x360:r=30,drawbox=c=white:t=fill:enable='lt(mod(n,30),2)'" \
	-f lavfi -i "aevalsrc='if(lt(mod(t,1),0.05),0.8*sin(2*PI*1000*t),0)':s=48000:c=mono" -t 60 -g 60 "${slow[@]}" -c:a aac -b:a 96k -f mpegts media/sync.ts
for c in gray blue; do make -f lavfi -i color=$c:s=640x360:r=30 -f lavfi -i sine=r=48000:f=440 -t 60 -ac 2 -g 60 "${flat[@]}" -c:a aac -b:a 128k -f mpegts media/$c.ts; done
# 加上雜點，位元率才夠高。不然中繼站會當成訊號弱
make -f lavfi -i 'color=gray:s=640x360:r=30,noise=alls=30:allf=t' -f lavfi -i sine=r=48000:f=440 -t 60 -ac 2 \
	-c:v libx265 -preset ultrafast -x265-params log-level=none:keyint=60:min-keyint=60:bframes=0:open-gop=0 -b:v 2500k -pix_fmt yuv420p -c:a aac -b:a 128k -f mpegts media/hevc.ts
# 聲音晚一點開始、早一點結束，重複播放時才會剛好接上，每一格都隔 33 毫秒
make -f lavfi -i testsrc2=size=1920x1080:rate=60 -itsoffset 0.05 -f lavfi -i sine=r=48000:f=440:d=19.9 -t 20 -ac 2 -g 120 "${smooth[@]}" -c:a aac -b:a 128k -f mpegts media/sixty.ts
make -f lavfi -i testsrc2=size=1920x1080:rate=30 -itsoffset 0.05 -f lavfi -i sine=r=48000:f=440:d=19.9 -t 20 -ac 2 -g 30 "${fast[@]}" -c:a aac -b:a 128k -f mpegts media/big.ts

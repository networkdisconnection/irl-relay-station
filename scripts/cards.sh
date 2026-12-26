#!/bin/sh
# 把使用者自己的圖片做成「馬上回來」的影片，一次一張。app 沒有 ffmpeg，所以由 cards 這個容器做。app 那邊是 relay/cards.py。
#
# 收到的是已經畫好的畫素，不是圖檔：瀏覽器先畫成固定的大小，這裡就不用解開別人給的檔案。
# 格式要跟 cards/make.sh 一樣，才接得上手機的畫面。只有 2 秒、一個完整的畫格，MediaMTX 會一直重播。
# 另外縮一張小的，給設定頁看。
#
# 怎麼交代：app 把 <名稱>.yuv 放好，再寫一行「<名稱> <寬>x<高>」到 ask。做好會有 <名稱>.mp4，做不出來是 <名稱>.bad。
hd='setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709'      # 要先說畫素是哪一種，不然 ffmpeg 會自己猜，顏色就變了
cd /work && rm -rf ./* && mkfifo -m 600 ask && exec 3<>ask || exit 1
while read -r name size <&3; do
	case $name in '' | *[!0-9a-f]*) continue ;; esac
	case $size in 1920x1080 | 1080x1920) ;; *) continue ;; esac
	if timeout 60 ffmpeg -nostdin -hide_banner -loglevel quiet -y -threads 1 -filter_threads 1 \
		-f rawvideo -pix_fmt yuv420p -s $size -r 30 -i $name.yuv -f lavfi -i anullsrc=r=48000:cl=stereo \
		-map 0:v -map 1:a -vf "$hd,loop=loop=-1:size=1,setpts=N/30/TB" -t 2 \
		-c:v libx264 -preset veryfast -tune stillimage -crf 21 -maxrate 3000k -bufsize 3000k -profile:v high -level:v 4.0 \
		-g 60 -keyint_min 60 -sc_threshold 0 -bf 0 -threads 1 \
		-c:a aac -b:a 128k -movflags +faststart $name.part.mp4 \
		-map 0:v -frames:v 1 -vf "$hd,scale=480:480:force_original_aspect_ratio=decrease:out_color_matrix=bt601:out_range=pc,format=yuvj420p" -q:v 4 $name.jpg
	then mv $name.part.mp4 $name.mp4; else rm -f $name.part.mp4 $name.jpg; : >$name.bad; fi
	rm -f $name.yuv
done

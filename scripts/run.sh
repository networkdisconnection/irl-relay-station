#!/bin/sh
# 容器的進入點：隔離規則有生效，才執行後面的指令。
if ! /scripts/guard.sh; then
	echo "不啟動。請在主機上執行 ./ctl up"
	sleep 5
	exit 1
fi
exec "$@"

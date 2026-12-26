#!/usr/bin/env bash
# 拆掉 up.sh 架的東西。測試影片留著。
cd "$(dirname "$0")/../.." || exit 1
W=${WORK:-/tmp/irl-rig}
export DOCKER_HOST=unix://$W/docker.sock
docker ps -aq | xargs -r docker rm -f >/dev/null 2>&1
xargs -r kill < "$W/pids" 2>/dev/null
[ ! -s "$W/dockerd.pid" ] || kill "$(cat "$W/dockerd.pid")" 2>/dev/null
sleep 3
for n in vps ext pc home road; do ip netns del $n 2>/dev/null; done
rm -rf "$W" compose.override.yml
git remote remove origin 2>/dev/null
echo 已拆掉

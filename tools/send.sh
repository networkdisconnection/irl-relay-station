#!/usr/bin/env bash
# 換一台機器時，把某一版的程式和做好的映像送過去。在有這個 repo 的地方跑，見 docs/setup.md。
# 用法：tools/send.sh <版本> root@<新機器>
set -euo pipefail
cd "$(dirname "$0")/.."
version=${1:?要給版本，例如 v1.1.0} to=${2:?要給 root@新機器}
d=$(git show "$version:compose.yml" | sed -n 's/.*irl-relay-app@sha256:\([0-9a-f]\{12\}\).*/\1/p')
[ -n "$d" ] || { echo "$version 沒有釘映像，不能送"; exit 1; }
git fetch -q origin "image/$d"
git archive "$version" | ssh "$to" 'mkdir -p /opt/irl-relay && tar x -C /opt/irl-relay'
git cat-file blob FETCH_HEAD:image.tar.zst | ssh "$to" 'cat > /opt/irl-relay/image.tar.zst'
echo "$version 已經送到新機器，接著請在那裡執行 /opt/irl-relay/bootstrap.sh"

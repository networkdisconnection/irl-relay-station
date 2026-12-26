#!/usr/bin/env bash
# 把這次的結果推到 ci-log/<名稱> 分支，每次整個換掉。
# 這樣在 VPS 上開發時，用 git 就看得到結果，不用另外給它 GitHub 的 API 權杖。
# 有做出要放上正式環境的映像時，另外放進 image/<digest 前 12 碼> 分支，ctl 會去那裡拿。
set -euo pipefail
name=$1 out=${CI_OUT:-$PWD/ci-out}
auth="AUTHORIZATION: basic $(printf 'x-access-token:%s' "$TOKEN" | base64 -w0)"
push() ( # <資料夾> <分支> <說明>
	cd "$1"
	rm -rf .git
	git init -q -b log --object-format=sha256 .
	git add -A
	git -c user.name=ci -c user.email=ci@localhost commit -qm "$3"
	git -c http.extraheader="$auth" push -qf "https://github.com/$GITHUB_REPOSITORY.git" "log:refs/heads/$2"
)

rm -f "$out"/node.key "$out"/node.crt "$out"/env "$out"/app.tar
if [ "$STATUS" = success ] && [ -s "$out/image/digest" ]; then
	push "$out/image" "image/$(cut -c8-19 "$out/image/digest")" "app/ $(cat "$out/image/source")，檢查過的版本 $GITHUB_SHA"
fi
rm -rf "$out/image"
{
	echo "commit $GITHUB_SHA"
	echo "ref    $GITHUB_REF_NAME"
	echo "status $STATUS"
	echo "time   $(TZ=Asia/Taipei date '+%F %T')"
	cat "$out/result.txt" 2>/dev/null || true
} > "$out/SUMMARY.txt"
push "$out" "ci-log/$name" "$name $GITHUB_SHA $STATUS"

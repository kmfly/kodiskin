#!/bin/bash
# 오라클의 코드 받기: run.sh, run_cine21.sh, run_watcha.sh 가 함께 쓴다.
# 저장소 기록이 새로 쓰이면 pull --ff-only 는 실패하므로, 그때는 최신 master 로 맞춘다.
# 서버에서 직접 고친 것이 있으면 지우기 전에 <폴더>.local-날짜.patch 로 남긴다. .env 와 data 는 이 폴더 밖에 있다.
set -u
SRC=${1:-/opt/pkm-actor/src}
g() { git -c safe.directory="$SRC" -C "$SRC" "$@"; }
g pull -q --ff-only 2>/dev/null && exit 0
g fetch -q origin +refs/heads/master:refs/remotes/origin/master || exit 1
if [ -n "$(g status --porcelain --untracked-files=no)" ]; then
    g diff HEAD --binary > "$SRC.local-$(date +%Y%m%d%H%M%S).patch" || exit 1
fi
g reset -q --hard refs/remotes/origin/master

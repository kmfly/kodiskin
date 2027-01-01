#!/bin/bash
# 씨네21 평점 DB 주간 수집·게시 (오라클 root crontab). 토큰은 /opt/pkm-actor/.env 의 GITHUB_TOKEN 을 같이 쓴다.
set -u
exec 9>/opt/pkm-ratings/cine21.lock
flock -n 9 || { echo "$(date) 이미 도는 중"; exit 0; }
bash /opt/pkm-actor/src/tools/oracle/pull_code.sh || true
cd /opt/pkm-actor/src
set -a
[ -f /opt/pkm-actor/.env ] && . /opt/pkm-actor/.env
[ -f /opt/pkm-ratings/.env ] && . /opt/pkm-ratings/.env
set +a
export DATA_DIR=/opt/pkm-ratings/data
export PUBLISH="${CINE21_PUBLISH:-0}"
python3 /opt/pkm-actor/src/tools/oracle/ratings/cine21_build.py run

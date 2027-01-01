#!/bin/bash
# R859: 왓챠 평점 DB 매일 수집·게시 (오라클 root crontab).
#   50 6 * * * /opt/pkm-actor/src/tools/oracle/ratings/run_watcha.sh >> /opt/pkm-ratings/data/run_watcha.log 2>&1
# 브라우저(Playwright)는 도커 안에서만 돈다. 왓챠 접속만 NAS 중계(WATCHA_PROXY)로 나간다.
# 설정: /opt/pkm-actor/.env (GITHUB_TOKEN) + /opt/pkm-ratings/.env (WATCHA_PROXY, WATCHA_PUBLISH)
set -u
BASE=${PKM_RATINGS_BASE:-/opt/pkm-ratings}
APP=${WATCHA_APP:-/opt/pkm-actor/src/tools/oracle/ratings}
NAME=${WATCHA_CONTAINER:-pkm-watcha}
mkdir -p "$BASE/data"
exec 9>"$BASE/watcha.lock"
flock -n 9 || { echo "$(date) 이미 도는 중"; exit 0; }
git config --global --get-all safe.directory | grep -qx /opt/pkm-actor/src || git config --global --add safe.directory /opt/pkm-actor/src
bash /opt/pkm-actor/src/tools/oracle/pull_code.sh || true
set -a
[ -f /opt/pkm-actor/.env ] && . /opt/pkm-actor/.env
[ -f "$BASE/.env" ] && . "$BASE/.env"
set +a
if [ -z "${PLEX_TOKEN:-}" ]; then
    PLEX_TOKEN=$(grep -o 'PlexOnlineToken="[^"]*"' "/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/Preferences.xml" 2>/dev/null | cut -d'"' -f2)
fi
# 이미지에는 브라우저만 있고 파이썬 playwright 모듈은 없다 → /data/pylib 에 한 번만 설치해 두고 계속 쓴다
# 토큰은 값 없이 이름만 넘긴다 (ps 에 보이지 않게)
export PLEX_TOKEN GITHUB_TOKEN="${GITHUB_TOKEN:-}"
rc=1
SINCE=$(TZ=Asia/Seoul date '+%F %T')
END=$(( $(date +%s) + ${WATCHA_MAX_SEC:-14400} ))   # 전체 4시간. 넘으면 강제로 끝내 다음 날 작업을 막지 않는다
for try in 1 2 3 4; do
    docker rm -f "$NAME" >/dev/null 2>&1
    left=$(( END - $(date +%s) )); [ "$left" -gt 0 ] || { echo "$(date) 전체 시간 제한 — 끝냄"; break; }
    timeout -k 30 "$left" docker run --rm --init --name "$NAME" --network host --shm-size=1g \
        -v "$APP":/app:ro -v "$BASE/data":/data \
        -e TZ=Asia/Seoul -e PYTHONPATH=/data/pylib \
        -e DATA_DIR=/data -e PLEX_TOKEN -e GITHUB_TOKEN \
        -e WATCHA_PROXY="${WATCHA_PROXY:-}" -e PUBLISH="${WATCHA_PUBLISH:-0}" -e RUN_SINCE="$SINCE" \
        -e NEW_LIMIT="${NEW_LIMIT:-600}" -e REFRESH_LIMIT="${REFRESH_LIMIT:-200}" -e WATCHA_STALL_SEC="${WATCHA_STALL_SEC:-600}" \
        mcr.microsoft.com/playwright/python:v1.55.0-noble sh -c \
        '[ -d /data/pylib/playwright ] || python3 -m pip install -q --target /data/pylib playwright==1.55.0 || exit 1; exec python3 /app/watcha_build.py "$0"' "${1:-run}"
    rc=$?
    [ "$rc" = 75 ] || break   # 75 = 멈춤 감지 → 새 브라우저로 이어서
    echo "$(date) 멈춰서 다시 시작 ($try)"
done
docker rm -f "$NAME" >/dev/null 2>&1
[ "$rc" = 0 ] || echo "$(date) 끝 (오류 코드 $rc)"
exit "$rc"

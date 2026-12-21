#!/bin/bash
# R859: 왓챠 평점 DB 매일 수집·게시 (오라클 root crontab).
#   50 4 * * * /opt/pkm-actor/src/tools/oracle/ratings/run_watcha.sh >> /opt/pkm-ratings/data/run_watcha.log 2>&1
# 브라우저(Playwright)는 도커 안에서만 돈다. 왓챠 접속만 NAS 중계(WATCHA_PROXY)로 나간다.
# 설정: /opt/pkm-actor/.env (GITHUB_TOKEN) + /opt/pkm-ratings/.env (WATCHA_PROXY, WATCHA_PUBLISH)
set -u
mkdir -p /opt/pkm-ratings/data
exec 9>/opt/pkm-ratings/watcha.lock
flock -n 9 || { echo "$(date) 이미 도는 중"; exit 0; }
git -C /opt/pkm-actor/src pull -q --ff-only || true
set -a
[ -f /opt/pkm-actor/.env ] && . /opt/pkm-actor/.env
[ -f /opt/pkm-ratings/.env ] && . /opt/pkm-ratings/.env
set +a
if [ -z "${PLEX_TOKEN:-}" ]; then
    PLEX_TOKEN=$(grep -o 'PlexOnlineToken="[^"]*"' "/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/Preferences.xml" 2>/dev/null | cut -d'"' -f2)
fi
docker run --rm --network host --shm-size=1g \
    -v /opt/pkm-actor/src/tools/oracle/ratings:/app:ro -v /opt/pkm-ratings/data:/data \
    -e DATA_DIR=/data -e PLEX_TOKEN="$PLEX_TOKEN" -e GITHUB_TOKEN="${GITHUB_TOKEN:-}" \
    -e WATCHA_PROXY="${WATCHA_PROXY:-}" -e PUBLISH="${WATCHA_PUBLISH:-0}" \
    -e NEW_LIMIT="${NEW_LIMIT:-300}" -e REFRESH_LIMIT="${REFRESH_LIMIT:-200}" \
    mcr.microsoft.com/playwright/python:v1.55.0-noble python3 /app/watcha_build.py "${1:-run}"

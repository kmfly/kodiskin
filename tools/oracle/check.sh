#!/bin/bash
# R859: 오라클 자동 작업 상태 한 번에 보기 (비밀값은 "있음/없음"만 출력).
#   sudo bash /opt/pkm-actor/src/tools/oracle/check.sh
# 코드가 아직 없으면:  sudo bash -c "$(curl -fsSL https://raw.githubusercontent.com/kmfly/kodiskin/master/tools/oracle/check.sh)"
has() { [ -n "$(grep -E "^$1=.+" "$2" 2>/dev/null)" ] && echo 있음 || echo 없음; }
val() { grep -E "^$1=" "$2" 2>/dev/null | tail -1 | cut -d= -f2-; }
echo "== 코드 (/opt/pkm-actor/src) — 저장소 최신: $(git ls-remote https://github.com/kmfly/kodiskin refs/heads/master 2>/dev/null | cut -c1-7)"
git -C /opt/pkm-actor/src log --oneline -1 2>/dev/null || echo "없음 — 설치 필요"
for f in /opt/pkm-actor/.env /opt/pkm-ratings/.env; do
    echo "== $f"
    [ -f "$f" ] || { echo "파일 없음"; continue; }
    for k in GITHUB_TOKEN TMDB_API_KEY; do echo "$k: $(has $k $f)"; done
    for k in PUBLISH CINE21_PUBLISH WATCHA_PUBLISH WATCHA_PROXY; do v=$(val $k $f); [ -n "$v" ] && echo "$k=$v"; done
done
echo "== 예약 (root crontab)"
crontab -l 2>/dev/null | grep -E "pkm|cine21|watcha" || echo "없음"
echo "== 마지막 로그"
for l in /opt/pkm-actor/data/run.log /opt/pkm-ratings/data/run.log /opt/pkm-ratings/data/run_cine21.log /opt/pkm-ratings/data/run_watcha.log; do
    echo "-- $l"; tail -n 4 "$l" 2>/dev/null || echo "없음"
done
echo "== Tailscale"
tailscale status 2>/dev/null | head -5 || echo "설치 안 됨"
echo "== 도커"
docker --version 2>/dev/null || echo "없음"
P=$(val WATCHA_PROXY /opt/pkm-ratings/.env)
if [ -n "$P" ]; then
    echo "== 왓챠 중계 시험 ($P)"
    curl -s -o /dev/null -w "왓챠 응답 %{http_code} (200 이면 정상)\n" --max-time 20 -x "${P/socks5:/socks5h:}" https://pedia.watcha.com/ko
fi
echo "== 오라클에서 바로 (중계 없이, 403 이 정상)"
curl -s -o /dev/null -w "%{http_code}\n" --max-time 20 https://pedia.watcha.com/ko

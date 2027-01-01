#!/bin/bash
# R812: 오라클 배우 DB 매일 갱신. root crontab 에서 실행:
#   30 3 * * * /opt/pkm-actor/src/tools/oracle/actor/run.sh >> /opt/pkm-actor/data/run.log 2>&1
# 순서: 코드 받기 → 수집(Plex 켜진 상태) → [번역할 게 있으면] Plex 멈춤 (구글 마운트는 그대로) → 번역기 켬 → 번역 → 번역기 끔 → Plex 켬
#       → 마스터에 넣기 → 게시 (PUBLISH=1, 바뀐 게 있고 PUBLISH_DAYS 지났을 때만)
set -u
BASE=${PKM_ACTOR_BASE:-/opt/pkm-actor}
SRC=$BASE/src
PY="python3 $SRC/tools/oracle/actor/pkm_actor.py"
MEDIA="bash $SRC/tools/oracle/media_ctl.sh"
MODELS=${OLLAMA_MODELS_DIR:-/opt/pkm-translator/models}
say() { echo "$(date '+%m-%d %T') [run] $*"; }

exec 9>"$BASE/run.lock"
flock -n 9 || { say "이미 실행 중"; exit 0; }
say "시작"
bash "$SRC/tools/oracle/pull_code.sh" "$SRC" || say "코드 받기 실패 (있는 코드로 계속)"
set -a; . "$BASE/.env"; set +a
export DATA_DIR=$BASE/data OLLAMA_URL=http://127.0.0.1:11434

$PY collect || { say "수집 실패"; exit 1; }

if ! $PY need-translate; then
    say "번역할 것 없음"
elif [ "${TRANSLATOR:-local}" = gemini ]; then
    # Gemini 무료 (KM 2026-12-31): 글만 주고받아 Plex 를 멈추지 않는다. 못 한 것은 다음 날. 되돌리기: .env 의 TRANSLATOR=local
    timeout 60m $PY translate-gemini || say "Gemini 번역을 못 함 — 남은 건 다음 날"
else
    restore() {
        docker rm -f pkm-translator >/dev/null 2>&1
        if $MEDIA start; then say "Plex 다시 켬"; else say "Plex 다시 켜기 실패 — media_ctl.sh status 확인"; fi
    }
    trap restore EXIT
    $MEDIA stop || { say "멈추기 실패 — 번역 건너뜀"; exit 1; }
    docker rm -f pkm-translator >/dev/null 2>&1
    docker run -d --name pkm-translator -p 127.0.0.1:11434:11434 --memory 10g \
        -v "$MODELS":/root/.ollama -e OLLAMA_NUM_PARALLEL=1 -e OLLAMA_MAX_LOADED_MODELS=1 -e OLLAMA_KEEP_ALIVE=10m \
        ollama/ollama >/dev/null || exit 1
    for i in $(seq 60); do curl -s 127.0.0.1:11434/api/tags >/dev/null && break; sleep 2; done
    # 2시간: 첫 FF 스캔(06:05) 전에 Plex 가 돌아와야 한다
    timeout ${TRANSLATE_HOURS:-2}h $PY translate || say "번역 중단 (시간 초과나 오류) — 남은 건 다음 날"
    restore
    trap - EXIT
fi

$PY merge
$PY publish-if-due
$PY translate-flag
$PY status
say "끝"

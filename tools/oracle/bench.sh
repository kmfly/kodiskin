#!/bin/bash
# 오라클 번역 속도 실측. 실행: sudo bash bench.sh
# 하는 일: Plex·rclone(gds2) 잠시 멈춤 → 번역기(translategemma:12b) 실행 → 배우 3명 번역 시간·메모리 측정
#          → 번역기 끄기 → rclone 켜기 → Plex 켜기. 오류나 Ctrl+C 에도 마지막 복구는 꼭 함.
set -u
DIR=/opt/pkm-translator
MODEL=translategemma:12b
mkdir -p $DIR/models && cd $DIR
PLEX_SVC=$(systemctl list-unit-files 2>/dev/null | awk '/plexmediaserver/ {print $1; exit}')
GDS_WAS=$(docker inspect -f '{{.State.Running}}' gds2 2>/dev/null)
restore() {
    echo "== 복구: 번역기 끄기 → rclone(gds2) → Plex"
    docker rm -f pkm-translator >/dev/null 2>&1
    if [ "$GDS_WAS" = "true" ]; then docker start gds2 >/dev/null && echo "gds2 켬"; sleep 20; fi
    if [ -n "$PLEX_SVC" ]; then systemctl start "$PLEX_SVC" && echo "Plex 켬 ($PLEX_SVC)"; fi
    docker ps --format '{{.Names}} {{.Status}}'
    free -h | head -2
}
trap restore EXIT
curl -fsSL -o samples.json https://raw.githubusercontent.com/kmfly/kodiskin/master/tools/oracle/bench_samples.json || exit 1
echo "== 멈추기 전"; free -h | head -2
[ -n "$PLEX_SVC" ] && systemctl stop "$PLEX_SVC" && echo "Plex 멈춤 ($PLEX_SVC)"
[ "$GDS_WAS" = "true" ] && docker stop gds2 >/dev/null && echo "gds2 멈춤"
free -h | head -2
docker run -d --name pkm-translator -p 127.0.0.1:11434:11434 -v $DIR/models:/root/.ollama \
    -e OLLAMA_NUM_PARALLEL=1 -e OLLAMA_MAX_LOADED_MODELS=1 ollama/ollama >/dev/null || exit 1
for i in $(seq 30); do curl -s 127.0.0.1:11434/api/tags >/dev/null && break; sleep 2; done
echo "== 모델 받기 $MODEL (처음 한 번, 약 8GB)"; date +%T
curl -s 127.0.0.1:11434/api/pull -d "{\"model\":\"$MODEL\",\"stream\":false}"; echo; date +%T
( while sleep 5; do docker stats --no-stream --format '{{.MemUsage}}' pkm-translator; done > mem.log ) & MP=$!
python3 - "$MODEL" <<'PY'
import json, sys, time, urllib.request
model = sys.argv[1]; d = json.load(open("samples.json"))
for name, text in d["samples"]:
    t = time.time()
    body = json.dumps({"model": model, "stream": False, "messages": [{"role": "user", "content": d["prompt"] + text}],
                       "options": {"temperature": 0, "num_ctx": 2048, "num_predict": 1500}}).encode()
    r = json.load(urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:11434/api/chat", body, {"Content-Type": "application/json"}), timeout=3600))
    tok = r.get("eval_count", 0); sec = r.get("eval_duration", 1) / 1e9
    print("\n== %s: 영어 %d자, 걸린 시간 %.0f초, 출력 %d토큰 (%.1f토큰/초), 불러오기 %.0f초" % (
        name, len(text), time.time() - t, tok, tok / sec, r.get("load_duration", 0) / 1e9))
    print(r["message"]["content"][:400])
PY
kill $MP 2>/dev/null
echo "== 번역기 메모리 최대"; sort -h mem.log | tail -1

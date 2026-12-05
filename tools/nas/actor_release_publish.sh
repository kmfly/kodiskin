#!/bin/sh
# PKM 배우 DB 게시 - GitHub Releases 방식 (R602, R608 이름 검사 추가)
#   DB 파일은 kmfly/PKM-Ratings 의 Release 자산으로 올리고,
#   kodiskin 에는 manifest.json 만 커밋한다 (저장소가 매번 30MB씩 커지지 않게).
#   사용자 애드온(service.pkm.actor)은 manifest 의 url 에서 받으므로 그대로 동작한다.
#
#   sh actor_release_publish.sh --check    : 준비 상태만 확인 (아무것도 바꾸지 않음)
#   sh actor_release_publish.sh --install  : scripts/publish_actor_master.sh 를 이 방식으로 교체 (원본 백업)
#   (교체 후에는 매일 04:00 작업이 이 방식으로 게시)
set -eu

BASE="/volume1/docker/pkm-actor-master"
GH_REPO="kmfly/PKM-Ratings"
MASTER="$BASE/data/actor_ko_master.db"
BUILD="$BASE/scripts/build_actor_dist.py"
DIST_DB="$BASE/dist/actor_ko_master.db"
TARGET_REL="Plexkm.KM/actor"
LOCK="$BASE/publish_actor_master.lock"

if [ -d "$BASE/publish_repo/.git" ]; then REPO="$BASE/publish_repo"
else REPO="/volume1/docker/PKM_KodiRepo/kodiskin"; fi
G="git -c safe.directory=* -C $REPO"

check() {
    ok=1
    echo "게시 저장소   : $REPO"
    [ -d "$REPO/.git" ] || { echo "  [X] 저장소 없음"; ok=0; }
    command -v gh >/dev/null 2>&1 || { echo "  [X] gh 명령 없음"; ok=0; }
    if command -v gh >/dev/null 2>&1; then
        if gh release list --repo "$GH_REPO" --limit 1 >/dev/null 2>&1; then echo "  [O] gh 로 $GH_REPO Releases 접근 가능"
        else echo "  [X] gh 로 $GH_REPO 에 접근 못함 (gh auth status 확인)"; ok=0; fi
    fi
    # 최신을 받은 뒤, 새 가지 이름으로 시험 push(--dry-run)해 권한만 확인한다 (뒤처짐과 구분)
    if $G fetch -q origin master 2>/tmp/pkm_push_check.log \
       && $G push --dry-run origin refs/remotes/origin/master:refs/heads/pkm-push-check >>/tmp/pkm_push_check.log 2>&1; then
        echo "  [O] kodiskin push 권한"
    else
        echo "  [X] kodiskin push 실패 (dry-run). 오류:"
        sed -E 's#(://)[^@/]+@#\1***@#g' /tmp/pkm_push_check.log | tail -n 5 | sed 's/^/      /'
        ok=0
    fi
    [ -f "$MASTER" ] && echo "  [O] 마스터 DB $(wc -c < "$MASTER") bytes" || { echo "  [X] 마스터 DB 없음"; ok=0; }
    [ "$ok" = 1 ] && echo "준비 완료" || echo "준비 안 됨 - 위 [X] 를 먼저 해결해야 합니다"
    [ "$ok" = 1 ]
}

if [ "${1:-}" = "--check" ]; then check; exit $?; fi

if [ "${1:-}" = "--install" ]; then
    check || exit 1
    SELF="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
    DST="$BASE/scripts/publish_actor_master.sh"
    BK="$DST.before_release_$(date +%Y%m%d_%H%M%S)"
    cp -p "$DST" "$BK"
    cp "$SELF" "$DST"
    chmod 755 "$DST"
    sh -n "$DST"
    echo "교체 완료. 원본 백업: $BK"
    exit 0
fi

echo "======================================================================"
echo "PKM ACTOR MASTER - RELEASE PUBLISH (R602)  START $(date '+%Y-%m-%d %H:%M:%S')"
echo "======================================================================"
if ! mkdir "$LOCK" 2>/dev/null; then echo "[SKIP] 다른 게시가 실행 중"; exit 0; fi
trap 'rmdir "$LOCK" 2>/dev/null || true' EXIT INT TERM

echo "[1/6] 마스터 검증 + 배포본 생성"
python3 "$BUILD"
# R608: 배포본의 한글 이름 검사·보정 (기계번역 오류, 이니셜, 띄어쓰기, 약한 연결).
#   수동 수정표(actor_name_overrides.json)를 먼저 적용하고, 새로 들어온 배우는
#   같은 규칙으로 고친다. 고칠 수 없는 이름은 보고서에 남긴다. 실패하면 게시하지 않는다.
NAMEFIX="$BASE/scripts/actor_name_fix.py"
if [ -f "$NAMEFIX" ]; then
    mkdir -p "$BASE/name_reports"
    python3 "$NAMEFIX" "$DIST_DB" --overrides "$BASE/scripts/actor_name_overrides.json" \
        --state "$BASE/name_reports/state.json" \
        --report "$BASE/name_reports/actor_name_report_$(date +%Y%m%d_%H%M%S).txt"
    ls -1t "$BASE/name_reports"/actor_name_report_*.txt 2>/dev/null | tail -n +31 | xargs -r rm -f
fi
SHA="$(sha256sum "$DIST_DB" | awk '{print $1}')"
SIZE="$(wc -c < "$DIST_DB" | tr -d ' ')"
SHORT="$(echo "$SHA" | cut -c1-12)"
TAG="actor-master-$SHORT"
URL="https://github.com/$GH_REPO/releases/download/$TAG/actor_ko_master.db"
COUNT="$(python3 -c "import sqlite3,sys;print(sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True).execute('select count(*) from actors').fetchone()[0])" "$DIST_DB")"
echo "ACTORS $COUNT  SIZE $SIZE  SHA $SHA"

echo "[2/6] 게시 저장소 최신화"
$G fetch -q origin master
$G reset -q --hard origin/master
CUR="$(python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['actor']['sha256'])" "$REPO/$TARGET_REL/manifest.json" 2>/dev/null || true)"
if [ "$CUR" = "$SHA" ] && [ ! -f "$REPO/$TARGET_REL/actor_ko_master.db" ]; then
    echo "이미 같은 DB 가 게시되어 있음 - 종료"; exit 0
fi

echo "[3/6] Release 자산 올리기 ($TAG)"
if gh release view "$TAG" --repo "$GH_REPO" >/dev/null 2>&1; then
    gh release upload "$TAG" "$DIST_DB" --repo "$GH_REPO" --clobber
else
    gh release create "$TAG" "$DIST_DB" --repo "$GH_REPO" --title "PKM Actor Master $SHORT" \
        --notes "Actors: $COUNT / Size: $SIZE / SHA256: $SHA"
fi

echo "[4/6] 올린 자산 검증"
n=0
while :; do
    GOT="$(curl -sL --max-time 300 "$URL" | sha256sum | awk '{print $1}')"
    [ "$GOT" = "$SHA" ] && break
    n=$((n + 1)); [ $n -ge 6 ] && { echo "[ERROR] 자산 SHA 불일치 - manifest 는 바꾸지 않음"; exit 1; }
    sleep 10
done
echo "자산 SHA 확인"

echo "[5/6] manifest 갱신 (DB 파일은 저장소에서 제거)"
python3 - "$REPO/$TARGET_REL/manifest.json" "$SIZE" "$SHA" "$URL" "$COUNT" <<'PY'
import json, os, sys, datetime
path, size, sha, url, count = sys.argv[1:]
now = datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
data = {"schema": 1, "updated_at": now,
        "actor": {"version": now, "filename": "actor_ko_master.db", "size": int(size),
                  "sha256": sha, "url": url, "actors": int(count)}}
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=2)
    f.write("\n")
os.replace(tmp, path)
PY
$G add "$TARGET_REL/manifest.json"
if [ -f "$REPO/$TARGET_REL/actor_ko_master.db" ]; then $G rm -q "$TARGET_REL/actor_ko_master.db"; fi
$G -c user.name=KM -c user.email=90391001+kmfly@users.noreply.github.com commit -q -m "Update PKM actor master DB ($COUNT actors, release $TAG)"

echo "[6/6] push"
n=0
until $G push -q origin HEAD:master; do
    n=$((n + 1)); [ $n -ge 3 ] && { echo "[ERROR] push 실패"; exit 1; }
    echo "push 거부 - 최신을 받고 다시 시도 ($n)"
    $G pull -q --rebase origin master
done
echo "PKM ACTOR MASTER PUBLISH SUCCESS  ACTORS $COUNT  TAG $TAG  END $(date '+%Y-%m-%d %H:%M:%S')"

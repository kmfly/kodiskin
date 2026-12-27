#!/bin/bash
# 오라클 Plex 안전하게 멈추기/켜기. 번역 작업 전후에 쓴다.
# 구글 마운트(gds2)는 끊지 않는다: 끊긴 동안 스캔이 돌면 빈 폴더를 보고 영상을 삭제 처리할 수 있다 (2026-12-27).
# monit 이 멈춘 Plex 를 1~2분 안에 다시 켜므로, Plex 를 멈추는 동안 monit 도 멈춘다.
#   sudo bash media_ctl.sh status
#   sudo bash media_ctl.sh stop        monit → Plex 순서로 멈춤 (gds2 마운트는 그대로). 원래 상태 기억
#   sudo bash media_ctl.sh start       gds2 폴더·파일 읽기 확인 (꺼져 있으면 켬) → (원래 켜져 있었으면) Plex → monit
#   sudo bash media_ctl.sh test 5      멈추기/켜기를 5번 반복 시험 (Plex 포함), 끝나면 원래 상태로
set -u
GDS=${GDS_CONTAINER:-gds2}
MNT=${GDS_MOUNT:-/mnt/gds2}
STATE=${MEDIA_STATE:-/opt/pkm-translator/media_state}
PLEX=$(systemctl list-unit-files 2>/dev/null | awk '/plexmediaserver/ {print $1; exit}')
mkdir -p "$(dirname "$STATE")"

say() { echo "$(date +%T) $*"; }
plex_on() { [ -n "$PLEX" ] && systemctl is-active --quiet "$PLEX"; }
monit_on() { systemctl is-active --quiet monit; }
state_now() { echo "plex=$(plex_on && echo 1 || echo 0) gds=$(gds_on && echo 1 || echo 0) monit=$(monit_on && echo 1 || echo 0)"; }
gds_on() { [ "$(docker inspect -f '{{.State.Running}}' "$GDS" 2>/dev/null)" = "true" ]; }
gds_health() { docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$GDS" 2>/dev/null; }

clear_stale() {
    # 끊긴 연결 흔적(Transport endpoint is not connected 등)을 지운다. 정상 마운트가 없을 때만.
    if ! timeout 10 ls "$MNT" >/dev/null 2>&1 || grep -q " $MNT " /proc/mounts; then
        if ! gds_on; then
            umount -l "$MNT" 2>/dev/null; fusermount -uz "$MNT" 2>/dev/null; fusermount3 -uz "$MNT" 2>/dev/null
        fi
    fi
}

mount_ok() {
    # 폴더가 보이고, 첫 항목을 따라 내려가 만난 파일을 실제로 읽을 수 있어야 정상 (전체를 뒤지지 않음)
    grep -q " $MNT " /proc/mounts || return 1
    local d=$MNT e
    for i in $(seq 10); do
        e=$(timeout 20 ls -1 "$d" 2>/dev/null | head -1)
        [ -n "$e" ] || return 1
        d="$d/$e"
        if [ -f "$d" ]; then
            [ "$(timeout 60 head -c 1048576 "$d" 2>/dev/null | wc -c)" -gt 0 ]
            return
        fi
    done
    return 1
}

plex_ready() {
    for i in $(seq 60); do
        curl -s -m 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:32400/identity | grep -q 200 && return 0
        sleep 2
    done
    return 1
}

do_stop() {
    if [ ! -f "$STATE" ]; then
        state_now > "$STATE"
    fi
    say "원래 상태 기억: $(cat "$STATE")"
    if monit_on; then systemctl stop monit; say "monit 멈춤"; fi
    if plex_on; then systemctl stop "$PLEX"; fi
    for i in $(seq 30); do plex_on || break; sleep 1; done
    plex_on && { say "실패: Plex 가 멈추지 않음"; return 1; }
    say "Plex 멈춤 (gds2 마운트는 그대로)"
}

do_start() {
    # 인자 force_plex=1 이면 원래 상태와 상관없이 Plex 도 켠다 (시험용)
    local want_plex=0 want_gds=1 want_monit=0 rc=0
    [ -f "$STATE" ] && . <(tr ' ' '\n' < "$STATE") && want_plex=${plex:-0} && want_gds=${gds:-1} && want_monit=${monit:-0}
    [ "${1:-0}" = "1" ] && want_plex=1 && want_gds=1
    if [ "$want_gds" = "1" ]; then
        local ok=0
        for try in 1 2 3; do
            clear_stale
            gds_on || docker start "$GDS" >/dev/null 2>&1 || say "gds2 켜기 오류 (시도 $try)"
            for i in $(seq 60); do
                [ "$(gds_health)" = "healthy" ] || [ "$(gds_health)" = "none" ] && mount_ok && { ok=1; break; }
                sleep 2
            done
            [ $ok = 1 ] && break
            say "gds2 확인 실패 (시도 $try)"
            [ "$try" -lt 3 ] && docker stop -t 30 "$GDS" >/dev/null 2>&1   # 마지막에는 켜 둔 채 끝낸다 (늦게라도 붙게)
        done
        if [ $ok != 1 ]; then
            say "실패: gds2 가 정상으로 켜지지 않음 → Plex 와 monit 은 켜지 않음"
            return 1
        fi
        say "gds2 정상 (상태 $(gds_health), 파일 읽기 확인)"
    fi
    if [ "$want_plex" = "1" ] && [ -n "$PLEX" ]; then
        systemctl start "$PLEX"
        if plex_ready; then say "Plex 정상 (응답 확인)"; else say "실패: Plex 응답 없음"; rc=1; fi
    else
        say "Plex 는 원래 꺼져 있어서 켜지 않음"
    fi
    # Plex 응답이 없어도 monit 은 켠다 (마운트는 정상이므로 monit 이 Plex 를 살리게 둔다)
    if [ "$want_monit" = "1" ]; then systemctl start monit && say "monit 켬"; fi
    [ $rc = 0 ] && rm -f "$STATE"
    return $rc
}

do_status() {
    echo "Plex: $(plex_on && echo 켜짐 || echo 꺼짐)  gds2: $(gds_on && echo "켜짐($(gds_health))" || echo 꺼짐)  monit: $(monit_on && echo 켜짐 || echo 꺼짐)"
    echo "마운트: $(grep -q " $MNT " /proc/mounts && echo 있음 || echo 없음), 읽기: $(mount_ok && echo 정상 || echo 안 됨)"
    free -h | head -2
}

case "${1:-status}" in
    status) do_status ;;
    stop) do_stop ;;
    start) do_start ;;
    test)
        N=${2:-5}; ORIG=$(state_now)
        monit_on && systemctl stop monit   # 시험 중에 Plex 를 다시 켜지 못하게
        say "시험 시작: $N번 반복, 원래 상태 $ORIG"
        pass=0
        for n in $(seq "$N"); do
            say "===== $n / $N"
            rm -f "$STATE"; echo "plex=1 gds=1" > "$STATE"
            # 홀수 번째는 정리 없이 gds2 만 거칠게 멈춰 아까 같은 '끊긴 흔적'을 일부러 만든다
            if [ $((n % 2)) = 1 ]; then
                plex_on && systemctl stop "$PLEX"; docker stop -t 60 "$GDS" >/dev/null; say "정리 없이 멈춤 (흔적 남김)"
            else
                do_stop
            fi
            sleep 5
            t0=$(date +%s)
            if do_start 1; then pass=$((pass + 1)); say "통과 ($(( $(date +%s) - t0 ))초)"; else say "실패"; break; fi
        done
        say "결과: $pass / $N 통과"
        # 원래 상태로
        echo "$ORIG" > "$STATE"
        case "$ORIG" in *plex=0*) plex_on && systemctl stop "$PLEX" && say "원래대로 Plex 끔" ;; esac
        case "$ORIG" in *gds=0*) docker stop -t 60 "$GDS" >/dev/null && clear_stale && say "원래대로 gds2 끔" ;; esac
        case "$ORIG" in *monit=1*) systemctl start monit && say "monit 켬" ;; esac
        rm -f "$STATE"
        do_status
        [ "$pass" = "$N" ] ;;
    *) echo "사용법: $0 status|stop|start|test [횟수]"; exit 2 ;;
esac

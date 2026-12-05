# -*- coding: utf-8 -*-
"""R605: 왓챠 드라마 연결 보정 (R603b 다음에 적용)

  python3 watcha_tv_patch3.py [--check]

'방영-' 라이브러리(방영-드라마, 방영-외국 …)의 연도는 방송 연도라서, 재방송 드라마도 2026으로
들어온다. 그래서 '우리들의 블루스'(2022)가 같은 이름의 2026년 다른 작품(평가 1명)에 붙었다.

1) 방영 라이브러리 드라마는, 같은 제목이 보관 라이브러리(국내-드라마, 해외-미드 …)에
   딱 하나의 연도로 있으면 그 연도로 왓챠를 찾는다. (DB의 year 값은 그대로 둔다.
   PlexKM은 그 값으로 사용자 라이브러리와 연결한다.)
2) 이 보정으로 연도가 바뀌는 행 중 이미 다른 연도의 왓챠 작품에 붙은 행은 한 번 다시 수집한다.
3) 드라마는 제목이 정확히 같은 후보가 여럿이면 연도가 가장 가까운 후보를 고른다.
   (영화는 지금 방식 그대로)
"""
import os
import py_compile
import shutil
import sys
import tempfile
import time

TARGET = "/volume1/docker/PKM_Ratings/PKM_Ratings_Synology_v0.1/PKM_Watcha_Master_v0.1.py"
MARK = "R605_WATCHA"

HELPERS = '''

# R605_WATCHA: airing-section series year correction
def _r605_norm(value):
    return clean_title(pre_clean_query(value or ""))


def _r605_archive_years(plex_db_path):
    """{rating_key: archive_year} for series in '방영' sections whose title has
    exactly one year among the non-airing series sections."""
    conn = connect_readonly(plex_db_path)
    try:
        names = {str(s): str(t or "") for s, t in conn.execute("SELECT section_id, COALESCE(title,'') FROM sections")}
        airing = {s for s, t in names.items() if t.startswith("방영")}
        years = {}
        air_rows = []
        for rk, title, ot, year, sid in conn.execute(
                "SELECT rating_key, COALESCE(title,''), COALESCE(original_title,''), year, COALESCE(section_id,'') "
                "FROM items WHERE plex_type='show'"):
            y = safe_int_year(year)
            if str(sid) in airing:
                air_rows.append((str(rk), title, y))
            elif y:
                for n in {_r605_norm(title), _r605_norm(ot)}:
                    if n:
                        years.setdefault(n, set()).add(y)
        out = {}
        for rk, title, y in air_rows:
            ys = years.get(_r605_norm(title)) or set()
            if len(ys) == 1:
                ay = next(iter(ys))
                if ay != y:
                    out[rk] = ay
        return out
    finally:
        conn.close()


def _r605_apply(plex_db_path, out_db_path, pending):
    import dataclasses as _dc
    try:
        fix = _r605_archive_years(plex_db_path)
    except Exception as exc:
        log_print("R605 archive-year map failed:", exc)
        return pending
    conn = sqlite3.connect(out_db_path, timeout=30)
    try:
        if fix and not conn.execute("SELECT 1 FROM build_meta WHERE key='r605_rerun'").fetchone():
            n = 0
            for rk, ay in fix.items():
                n += conn.execute(
                    "UPDATE watcha_ratings SET match_status='PENDING' WHERE rating_key=? AND media_type='show' "
                    "AND match_status IN ('MATCHED','RATING_MISSING','NO_MATCH') "
                    "AND COALESCE(watcha_year,'')<>?", (rk, str(ay))).rowcount
            conn.execute("INSERT OR REPLACE INTO build_meta(key, value) VALUES('r605_rerun', ?)", (now_text(),))
            conn.commit()
            log_print("R605 airing series re-crawl: %d" % n)
            if n:
                pending = load_pending_rows(out_db_path)
    finally:
        conn.close()
    out = []
    changed = 0
    for m in pending:
        ay = fix.get(m.rating_key) if m.media_type == "show" else None
        if ay:
            m = _dc.replace(m, year=ay)
            changed += 1
        out.append(m)
    log_print("R605 airing series year fix: %d of %d candidates" % (changed, len(fix)))
    return out
'''

EDITS = [
    # helpers after the season guard
    ("""def find_best_movie(movie: MovieRow, candidates: Sequence[WatchaCandidate]) -> Optional[WatchaMatch]:
""", HELPERS.lstrip("\n") + """

def find_best_movie(movie: MovieRow, candidates: Sequence[WatchaCandidate]) -> Optional[WatchaMatch]:
"""),
    # series: among exact titles pick the closest year (R605_WATCHA)
    ("""    # 1) exact title, wider year tolerance for imported/release-year differences.
""", """    if getattr(movie, "media_type", "movie") == "show" and target_year:  # R605_WATCHA
        def _r605_dist(c):
            cy = safe_int_year(c.year)
            return abs(target_year - cy) if cy else 99
        candidates = sorted(candidates, key=_r605_dist)

    # 1) exact title, wider year tolerance for imported/release-year differences.
"""),
    # use it right after the pending rows are loaded
    ("""        pending = load_pending_rows(args.out)
        log_print("Watcha crawl targets :", len(pending))
""", """        pending = load_pending_rows(args.out)
        pending = _r605_apply(args.plex_db, args.out, pending)  # R605_WATCHA
        log_print("Watcha crawl targets :", len(pending))
"""),
]


def main():
    check = "--check" in sys.argv
    src = open(TARGET, encoding="utf-8").read()
    if MARK in src:
        print("이미 적용되어 있습니다.")
        return 0
    if "R603B_WATCHA" not in src:
        print("중단: R603b 패치(watcha_tv_patch2.py)가 먼저 적용되어야 합니다.")
        return 1
    bad = [i for i, (a, _b) in enumerate(EDITS, 1) if src.count(a) != 1]
    if bad:
        print("중단: 바꿀 위치가 다릅니다 (%s). 아무것도 바꾸지 않았습니다." % ", ".join(map(str, bad)))
        return 1
    new = src
    for a, b in EDITS:
        new = new.replace(a, b)
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as f:
        f.write(new)
        tmp = f.name
    py_compile.compile(tmp, doraise=True)
    os.remove(tmp)
    if check:
        print("확인 완료 - 적용 가능 (%d곳)" % len(EDITS))
        return 0
    bk = TARGET + ".before_r605_%s" % time.strftime("%Y%m%d_%H%M%S")
    shutil.copy2(TARGET, bk)
    with open(TARGET, "w", encoding="utf-8") as f:
        f.write(new)
    print("적용 완료. 백업:", bk)
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--target":
        TARGET = sys.argv[2]
        del sys.argv[1:3]
    sys.exit(main())

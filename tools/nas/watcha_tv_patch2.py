# -*- coding: utf-8 -*-
"""R603b: 왓챠 수집 보완 (R603 다음에 적용)

  python3 watcha_tv_patch2.py [--check]

1) 평점 읽기: 숫자가 '평균 별점' 앞에 오는 페이지 형식("2.0 평균 별점 (4명)")도 읽는다.
2) 드라마: 원본 제목에 없는 '시즌 2' 이상 페이지에는 연결하지 않는다 (시즌 1/제목만 있는 페이지 우선).
3) 다시 수집:
   - 드라마 행 중 평점을 못 읽었거나 다른 시즌에 붙은 행은 한 번 다시 수집한다.
   - data/watcha_retry_missing.txt 파일이 있으면 영화의 '평점 누락' 행도 다시 수집하고 파일을 지운다.
"""
import os
import py_compile
import shutil
import sys
import tempfile
import time

TARGET = "/volume1/docker/PKM_Ratings/PKM_Ratings_Synology_v0.1/PKM_Watcha_Master_v0.1.py"
MARK = "R603B_WATCHA"

EDITS = [
    # 1) rating before "평균 별점"
    ("""    count = None
    count_patterns = (""", """    if rating is None:  # R603B_WATCHA: "2.0 평균 별점 (4명)" layout
        m = re.search(r"([0-5](?:\\.[0-9])?)\\s*평균\\s*별점", body_text)
        if m:
            rating = float(m.group(1))
            m2 = re.search(r"평균\\s*별점\\s*\\(([0-9,\\.]+\\s*(?:만)?명)\\)", body_text)
            if m2:
                return rating, re.sub(r"\\s+", "", m2.group(1))

    count = None
    count_patterns = ("""),
    ("""                page.wait_for_function("() => document.body && document.body.innerText.includes('평균')", timeout=min(1200, timeout_ms))""",
     """                page.wait_for_function("() => document.body && document.body.innerText.includes('평균')", timeout=min(3000, timeout_ms))"""),
    # 2) other-season guard for series (phase 1)
    ("""def find_best_movie(movie: MovieRow, candidates: Sequence[WatchaCandidate]) -> Optional[WatchaMatch]:
    if not candidates:
        return None
""", """_R603B_SEASON = re.compile(r"(?:시즌|season|파트|part)\\s*([0-9]+)", re.I)


def _r603b_other_season(movie, cand_title):
    found = [int(x) for x in _R603B_SEASON.findall(cand_title or "")]
    if not found or max(found) < 2:
        return False
    own = {int(x) for x in _R603B_SEASON.findall("%s %s" % (movie.title, movie.original_title))}
    return not (set(found) & own)


def find_best_movie(movie: MovieRow, candidates: Sequence[WatchaCandidate]) -> Optional[WatchaMatch]:
    if getattr(movie, "media_type", "movie") == "show":
        candidates = [c for c in candidates if not _r603b_other_season(movie, c.title)]
    if not candidates:
        return None
"""),
    # 3) one-time re-crawl
    ("""        log_print("R603 seed: new movies=%d new series=%d (cap %d)" % (len(new_movies), len(new_shows), cap))""",
     """        log_print("R603 seed: new movies=%d new series=%d (cap %d)" % (len(new_movies), len(new_shows), cap))
        if not conn.execute("SELECT 1 FROM build_meta WHERE key='r603b_show_retry'").fetchone():
            n = conn.execute("UPDATE watcha_ratings SET match_status='PENDING' WHERE media_type='show' "
                             "AND (match_status='RATING_MISSING' OR watcha_title LIKE '%시즌%' OR watcha_title LIKE '%Season%')").rowcount
            conn.execute("INSERT OR REPLACE INTO build_meta(key, value) VALUES('r603b_show_retry', ?)", (now_text(),))
            log_print("R603B series retry: %d" % n)
        flag = os.path.join(DATA_DIR, "watcha_retry_missing.txt")
        if os.path.exists(flag):
            n = conn.execute("UPDATE watcha_ratings SET match_status='PENDING' WHERE match_status='RATING_MISSING'").rowcount
            try:
                os.remove(flag)
            except Exception:
                pass
            log_print("R603B rating-missing retry: %d" % n)"""),
]


def main():
    check = "--check" in sys.argv
    src = open(TARGET, encoding="utf-8").read()
    if MARK in src:
        print("이미 적용되어 있습니다.")
        return 0
    if "R603_WATCHA_TV" not in src:
        print("중단: R603 패치(watcha_tv_patch.py)가 먼저 적용되어야 합니다.")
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
    bk = TARGET + ".before_r603b_%s" % time.strftime("%Y%m%d_%H%M%S")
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

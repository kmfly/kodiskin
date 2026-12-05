# -*- coding: utf-8 -*-
"""R603: 왓챠 수집에 드라마 추가 + 영화 TMDB ID 기록 (PKM_Watcha_Master_v0.1.py 패치)

  python3 watcha_tv_patch.py            : 패치 적용 (원본 백업, 이미 적용됐으면 아무것도 안 함)
  python3 watcha_tv_patch.py --check    : 바꿀 위치만 확인

바뀌는 것
  - watcha_ratings 에 media_type('movie'|'show'), tmdb_id 칸 추가 (기존 행은 그대로, 영화 TMDB ID는 채움)
  - 드라마 라이브러리의 시리즈도 수집 (왓챠 코드 t...). 한 번 실행에 새 시리즈는 최대
    PKM_WATCHA_TV_PER_RUN 편 (기본 1500) 만 넣어, 그날 수집이 끝나야 게시되는 구조를 유지한다.
  - 대상 라이브러리: 이름에 PKM_WATCHA_TV_SECTIONS (기본 드라마,미드,일드,중드,외국,시트콤) 중 하나가 들어간 TV 라이브러리
"""
import os
import py_compile
import shutil
import sys
import tempfile
import time

TARGET = "/volume1/docker/PKM_Ratings/PKM_Ratings_Synology_v0.1/PKM_Watcha_Master_v0.1.py"
MARK = "R603_WATCHA_TV"

EDITS = [
    # 1) row type carries media type and TMDB id (defaults keep old positional calls working)
    ("""@dataclass(frozen=True)
class MovieRow:
    rating_key: str
    title: str
    original_title: str
    year: Optional[int]
    section_id: str
""", """@dataclass(frozen=True)
class MovieRow:
    rating_key: str
    title: str
    original_title: str
    year: Optional[int]
    section_id: str
    media_type: str = "movie"   # R603_WATCHA_TV
    tmdb_id: str = ""
"""),
    # 2) snapshot: movies + drama series, TMDB id from the Plex guid
    ("""def load_movie_snapshot(plex_db_path: str, limit: int = 0, random_order: bool = False) -> List[MovieRow]:
    conn = connect_readonly(plex_db_path)""", """def _r603_tmdb(raw_json):
    import json as _json
    try:
        m = _json.loads(raw_json or "{}")
    except Exception:
        return ""
    vals = [m.get("guid"), (m.get("attrs") or {}).get("guid")]
    for g in m.get("guids") or []:
        vals.append(g.get("id") if isinstance(g, dict) else g)
    for v in vals:
        v = str(v or "")
        x = re.search(r"tmdb://(\\d+)", v) or re.search(r"://MT(\\d+)", v)
        if x:
            return x.group(1)
    return ""


def _r603_tv_sections(conn):
    words = [w.strip() for w in os.environ.get("PKM_WATCHA_TV_SECTIONS", "드라마,미드,일드,중드,외국,시트콤").split(",") if w.strip()]
    out = []
    try:
        for sid, title in conn.execute("SELECT section_id, COALESCE(title,'') FROM sections"):
            if any(w in title for w in words):
                out.append(str(sid))
    except Exception:
        pass
    return out


def load_movie_snapshot(plex_db_path: str, limit: int = 0, random_order: bool = False) -> List[MovieRow]:
    # R603_WATCHA_TV: movies (with TMDB id) + drama series
    conn = connect_readonly(plex_db_path)
    try:
        rows = []
        for rk, title, ot, year, sid, raw in conn.execute(
                "SELECT rating_key, COALESCE(title,''), COALESCE(original_title,''), year, COALESCE(section_id,''), raw_json "
                "FROM items WHERE plex_type='movie' OR kodi_type='movie' ORDER BY CAST(rating_key AS INTEGER), rating_key"):
            if rk and title:
                rows.append(MovieRow(str(rk), title, ot or "", safe_int_year(year), str(sid or ""), "movie", _r603_tmdb(raw)))
        if os.environ.get("PKM_WATCHA_TV", "1") != "0":
            secs = _r603_tv_sections(conn)
            if secs:
                q = ("SELECT rating_key, COALESCE(title,''), COALESCE(original_title,''), year, COALESCE(section_id,'') "
                     "FROM items WHERE plex_type='show' AND section_id IN (%s) ORDER BY added_at DESC" % ",".join("?" * len(secs)))
                for rk, title, ot, year, sid in conn.execute(q, secs):
                    if rk and title:
                        rows.append(MovieRow(str(rk), title, ot or "", safe_int_year(year), str(sid or ""), "show", ""))
        return rows
    finally:
        conn.close()


def _r603_unused_old_load_movie_snapshot(plex_db_path: str, limit: int = 0, random_order: bool = False) -> List[MovieRow]:
    conn = connect_readonly(plex_db_path)"""),
    # 3) schema: new columns
    ("""        conn.execute("CREATE INDEX IF NOT EXISTS idx_watcha_ratings_status ON watcha_ratings(match_status)")""",
     """        _cols = {r[1] for r in conn.execute("PRAGMA table_info(watcha_ratings)")}
        if "media_type" not in _cols:
            conn.execute("ALTER TABLE watcha_ratings ADD COLUMN media_type TEXT DEFAULT 'movie'")
        if "tmdb_id" not in _cols:
            conn.execute("ALTER TABLE watcha_ratings ADD COLUMN tmdb_id TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_watcha_ratings_status ON watcha_ratings(match_status)")"""),
    # 4) seed: insert with type/id, cap new series per run, backfill id/type on existing rows
    ("""        if overwrite:
            conn.execute("DELETE FROM watcha_ratings")
        conn.executemany(
            \"\"\"
            INSERT OR IGNORE INTO watcha_ratings
                (rating_key, title, original_title, year, section_id, match_status, updated_at)
            VALUES (?, ?, ?, ?, ?, 'PENDING', ?)
            \"\"\",
            [
                (m.rating_key, m.title, m.original_title, m.year, m.section_id, now_text())
                for m in movies
            ],
        )""", """        if overwrite:
            conn.execute("DELETE FROM watcha_ratings")
        have = {r[0] for r in conn.execute("SELECT rating_key FROM watcha_ratings")}
        cap = 1500
        try:  # /data/watcha_tv_per_run.txt (the container gets no host environment)
            cap = int(open(os.path.join(DATA_DIR, "watcha_tv_per_run.txt")).read().strip())
        except Exception:
            pass
        new_movies = [m for m in movies if m.media_type != "show" and m.rating_key not in have]
        new_shows = [m for m in movies if m.media_type == "show" and m.rating_key not in have][:max(0, cap)]
        conn.executemany(
            \"\"\"
            INSERT OR IGNORE INTO watcha_ratings
                (rating_key, title, original_title, year, section_id, match_status, updated_at, media_type, tmdb_id)
            VALUES (?, ?, ?, ?, ?, 'PENDING', ?, ?, ?)
            \"\"\",
            [
                (m.rating_key, m.title, m.original_title, m.year, m.section_id, now_text(), m.media_type, m.tmdb_id or None)
                for m in new_movies + new_shows
            ],
        )
        conn.executemany(
            "UPDATE watcha_ratings SET tmdb_id=?, media_type=? WHERE rating_key=? "
            "AND (COALESCE(tmdb_id,'')<>? OR COALESCE(media_type,'')<>?)",
            [(m.tmdb_id or None, m.media_type, m.rating_key, m.tmdb_id or "", m.media_type)
             for m in movies if m.rating_key in have],
        )
        log_print("R603 seed: new movies=%d new series=%d (cap %d)" % (len(new_movies), len(new_shows), cap))"""),
    # 5) pending rows carry the type
    ("""            SELECT rating_key, title, COALESCE(original_title, ''), year, COALESCE(section_id, '')
              FROM watcha_ratings
             WHERE {where}""", """            SELECT rating_key, title, COALESCE(original_title, ''), year, COALESCE(section_id, ''),
                   COALESCE(media_type, 'movie'), COALESCE(tmdb_id, '')
              FROM watcha_ratings
             WHERE {where}"""),
    ("""        return [MovieRow(str(rk), t or "", ot or "", safe_int_year(y), s or "") for rk, t, ot, y, s in conn.execute(sql, params)]""",
     """        return [MovieRow(str(rk), t or "", ot or "", safe_int_year(y), s or "", mt or "movie", tid or "")
                for rk, t, ot, y, s, mt, tid in conn.execute(sql, params)]"""),
    # 6) search: TV cards are /ko/contents/t...
    ("""def search_watcha_dom(page, query: str, timeout_ms: int, candidate_limit: int = 5) -> List[WatchaCandidate]:""",
     """def search_watcha_dom(page, query: str, timeout_ms: int, candidate_limit: int = 5, kind: str = "movie") -> List[WatchaCandidate]:"""),
    ("""            page.wait_for_selector(MOVIE_LINK_SELECTOR, timeout=min(3000, timeout_ms))""",
     """            page.wait_for_selector(_r603_sel(kind), timeout=min(3000, timeout_ms))"""),
    ("""        for idx, link in enumerate(page.locator(MOVIE_LINK_SELECTOR).all()):""",
     """        for idx, link in enumerate(page.locator(_r603_sel(kind)).all()):"""),
    ("""            if code.startswith("m") and title_cand:""",
     """            if code.startswith("t" if kind == "show" else "m") and title_cand:"""),
    ("""def find_best_movie(movie: MovieRow, candidates: Sequence[WatchaCandidate]) -> Optional[WatchaMatch]:""",
     """def _r603_sel(kind):
    return 'a[href*="/ko/contents/t"]' if kind == "show" else MOVIE_LINK_SELECTOR


def find_best_movie(movie: MovieRow, candidates: Sequence[WatchaCandidate]) -> Optional[WatchaMatch]:"""),
    ("""        candidates = search_watcha_dom(page, query, timeout_ms, candidate_limit=candidate_limit)""",
     """        candidates = search_watcha_dom(page, query, timeout_ms, candidate_limit=candidate_limit, kind=movie.media_type)"""),
    ("""        candidates = search_watcha_dom(page, query, timeout_ms)
        last_candidates = candidates or last_candidates
        match = find_best_movie(movie, candidates)""",
     """        candidates = search_watcha_dom(page, query, timeout_ms, kind=movie.media_type)
        last_candidates = candidates or last_candidates
        match = find_best_movie(movie, candidates)"""),
]


def main():
    check = "--check" in sys.argv
    src = open(TARGET, encoding="utf-8").read()
    if MARK in src:
        print("이미 적용되어 있습니다.")
        return 0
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
    bk = TARGET + ".before_tv_%s" % time.strftime("%Y%m%d_%H%M%S")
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

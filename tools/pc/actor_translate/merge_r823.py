"""R823: 배우 DB 에 집 PC 결과 합치기 (클라우드나 어느 PC 에서든). 게시는 하지 않는다.

    python merge_r823.py <게시된 배우DB> <출력DB> [폴더]
폴더(기본: 이 파일 위치)에서 retrans_r821.db, roles_r822.db, places_r824.db(있으면) 를 읽는다.
- R821: bio.ok=1 → actors.korean_biography, biography_source='tmdb_en_translategemma12b'
- R822: 표 role_ko(src PK, src_norm, ko) + 색인. 규칙 보정 FIX 적용
- R824: 표 place_ko(src PK, ko). 정리: 같은 단어 연속 중복 제거 ("슬로베니아 슬로베니아 공화국" → "슬로베니아 공화국")
  (원문에 없는 행정구역 덧붙임·중국 지명 표기는 표본을 보고 따로 고칠 것)
배우 수가 바뀌면 멈춘다. integrity_check · ANALYZE · VACUUM.
"""
import os, re, shutil, sqlite3, sys
import roles_r822 as R

FIX = {"Additional Voices": "추가 목소리", "Additional Voice": "추가 목소리", "Bar Patron": "바 손님", "Moss": "모스"}
PLACE_FIX = {"리모델포주": "림포포주", "하남성 로양": "허난성 뤄양"}


def dedupe(ko):
    w = ko.split()
    out = []
    for x in w:
        if out and (x == out[-1] or x.startswith(out[-1]) and len(out[-1]) >= 3):
            out[-1] = x if len(x) > len(out[-1]) else out[-1]
            continue
        out.append(x)
    return " ".join(out)


def main():
    src, dst = sys.argv[1], sys.argv[2]
    here = sys.argv[3] if len(sys.argv) > 3 else os.path.dirname(os.path.abspath(__file__))
    shutil.copyfile(src, dst)
    m = sqlite3.connect(dst)
    n0 = m.execute("SELECT COUNT(*) FROM actors").fetchone()[0]
    r = sqlite3.connect(os.path.join(here, "retrans_r821.db"))
    up = 0
    for t, ko in r.execute("SELECT tmdb_id, ko FROM bio WHERE ok=1 AND ko<>''"):
        up += m.execute("UPDATE actors SET korean_biography=?, biography_source='tmdb_en_translategemma12b', "
                        "updated_at=datetime('now') WHERE tmdb_id=?", (ko, t)).rowcount
    print("R821 소개", up)
    g = sqlite3.connect(os.path.join(here, "roles_r822.db"))
    tr = {s: k for s, k in g.execute("SELECT src, ko FROM part WHERE ok=1")}
    tr.update(FIX)
    rows = []
    for s, _c in g.execute("SELECT src, cnt FROM role"):
        ko = R.compose(s, tr)
        if ko:
            rows.append((s, " ".join(s.lower().split()), ko))
    m.execute("DROP TABLE IF EXISTS role_ko")
    m.execute("CREATE TABLE role_ko(src TEXT PRIMARY KEY, src_norm TEXT, ko TEXT)")
    m.executemany("INSERT OR REPLACE INTO role_ko VALUES(?,?,?)", rows)
    m.execute("CREATE INDEX idx_role_ko_norm ON role_ko(src_norm)")
    print("R822 배역", len(rows))
    p = os.path.join(here, "places_r824.db")
    if os.path.isfile(p):
        pl = sqlite3.connect(p)
        prow = []
        for s, ko in pl.execute("SELECT src, ko FROM place WHERE ok=1 AND ko<>''"):
            for a, b in PLACE_FIX.items():
                ko = ko.replace(a, b)
            prow.append((s, dedupe(ko)))
        m.execute("DROP TABLE IF EXISTS place_ko")
        m.execute("CREATE TABLE place_ko(src TEXT PRIMARY KEY, ko TEXT)")
        m.executemany("INSERT OR REPLACE INTO place_ko VALUES(?,?)", prow)
        print("R824 출생지", len(prow))
    m.execute("INSERT OR REPLACE INTO actor_master_meta(key,value) VALUES('built_by','R823 merge')")
    m.commit()
    if m.execute("SELECT COUNT(*) FROM actors").fetchone()[0] != n0:
        raise SystemExit("배우 수가 바뀜")
    if m.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise SystemExit("무결성 실패")
    m.execute("ANALYZE"); m.commit(); m.execute("VACUUM"); m.close()
    print("끝", dst, os.path.getsize(dst))


if __name__ == "__main__":
    main()

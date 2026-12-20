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
PLACE_FIX = {"리모델포주": "림포포주", "하남성 로양": "허난성 뤄양", "熊本": "구마모토", " (현 폴란드)": "",
             "폴란드 우치 노바루다": "폴란드 노바루다", "타인 앤 위어 너클슬": "타인 앤 위어 뉴캐슬어폰타인",
             "더럼 콘티 더럼 카운티": "더럼 카운티", "고트데센주": "오드센주", "아이오메 섬": "맨섬"}
# 중국·대만 지명 (한자 읽기·오역) — 결과가 중국/대만/타이완으로 시작할 때만, 낱말 단위
CN_FIX = {"흑룡강성": "헤이룽장성", "하남성": "허난성", "안휘성": "안후이성", "광동성": "광둥성", "광시성": "광시좡족자치구",
          "광시좡족자치주": "광시좡족자치구", "닝샤회족자치주": "닝샤후이족자치구", "내몽골자치주": "내몽골자치구",
          "다룐": "다롄", "다뤍": "다롄", "스좌우": "쑤저우", "시자좡": "스자좡", "합피": "허페이", "사흥": "사오싱",
          "쩨묄강": "전장", "황석": "황스", "태안": "타이안", "벤부": "벙부", "쳔더": "청더", "귀양": "구이양",
          "징주": "징저우", "시안닝": "셴닝", "미안양": "몐양", "하얼하르": "하이라얼", "셴양": "선양", "셴양시": "선양시",
          "젠난시": "지난시", "천수시": "톈수이시", "션젠": "선전", "헤강시": "허강시", "츠치하얼시": "치치하얼시",
          "하이코우": "하이커우", "리앙산": "량산", "내이장": "네이장", "로양": "뤄양", "솅양": "우루무치"}
PLACE_SRC_FIX = {"中国,江苏,镇江": "중국 장쑤성 전장", "Polonia": "폴란드", "Nowy Sącz, Poland": "폴란드 노비송치",
                 "日本·福冈县·北九州市": "일본 후쿠오카현 기타큐슈시"}
# 옛 국가·[now …] 표기가 든 원문은 번역이 자주 틀려 이번 판에서 뺀다 (다음 GPU 판에서 현재 지명 기준으로 다시)
HIST = re.compile(r"\[|\(now|obecnie|USSR|SSR|SFSR|Soviet|Yugoslav|Czechoslovakia|Empire|Kingdom of|Protectorate|Mandate|"
                  r"Presidency|German Democratic|GDR|West[- ]Germany|East Germany|Manchukuo|Austria-Hungary|Palestine|Rosja|"
                  r"ZSRR|British (India|Burma|Guiana)|Territory of|Dahomey|Upper Volta|Swaziland|Socialist Republic|"
                  r"People's Republic|Romanian SR", re.I)
PLACE_DROP = {"Columbia", "Municipal Borough of Barking", "Ceva", "Heroica Ciudad de Tlaxiaco"}
FOREIGN = re.compile(r"[A-Za-z\u0590-\u05ff\u0600-\u06ff\u0900-\u097f\u0250-\u02af\u3040-\u9fff]")


def place_fix(s, ko):
    """고친 한글 출생지, 뺄 것은 None."""
    if s in PLACE_SRC_FIX:
        return PLACE_SRC_FIX[s]
    if s.strip() in PLACE_DROP or HIST.search(s):
        return None
    for a, b in PLACE_FIX.items():
        ko = ko.replace(a, b)
    w = ko.split()
    if w and w[0] in ("중국", "대만", "타이완"):
        ko = " ".join(CN_FIX.get(x, x) for x in w)
    ko = dedupe(ko)
    if FOREIGN.search(ko.replace("D.C.", "").replace("D.C", "")):
        return None
    return ko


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
            ko = place_fix(s, ko)
            if ko:
                prow.append((s, ko))
        p2 = os.path.join(here, "places_r856.db")      # R856: 옛 지명은 현재 지명으로 다시 번역한 것
        if os.path.isfile(p2):
            seen = {x[0] for x in prow}
            n2 = 0
            for s, ko in sqlite3.connect(p2).execute("SELECT src, ko FROM place WHERE ok=1 AND ko<>''"):
                if s in seen or s.strip() in PLACE_DROP:
                    continue
                w = ko.split()
                if w and w[0] in ("중국", "대만", "타이완"):
                    ko = " ".join(CN_FIX.get(x, x) for x in w)
                ko = dedupe(ko)
                if ko and not FOREIGN.search(ko.replace("D.C.", "").replace("D.C", "")):
                    prow.append((s, ko))
                    n2 += 1
            print("R856 옛 지명", n2)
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

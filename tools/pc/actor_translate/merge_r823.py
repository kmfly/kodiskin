"""R823: 배우 DB 에 집 PC 결과 합치기 (클라우드나 어느 PC 에서든). 게시는 하지 않는다.

    python merge_r823.py <게시된 배우DB> <출력DB> [폴더]
폴더(기본: 이 파일 위치)에서 retrans_r821.db, roles_r822.db, places_r824.db(있으면) 를 읽는다.
- R821: bio.ok=1 → actors.korean_biography, biography_source='tmdb_en_translategemma12b'
- R825(R858): bios_r825.db(있으면) bio.ok=1 → 소개가 아직 없는 배우(biography_source='none')만 채움, biography_source=bio.source.
  괄호 안 원어 표기(한자·가나 등)는 지우고, 괄호 밖에 외국 문자가 남는 소개는 넣지 않는다 (clean_bio_r825)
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
PLACE_SRC_FIX = {"中国,江苏,镇江": "중국 장쑤성 전장", "Gothenburg, Västra Götalands län, Sweden": "스웨덴 베스트라예탈란드주 예테보리", "Polonia": "폴란드", "Nowy Sącz, Poland": "폴란드 노비송치",
                 "日本·福冈县·北九州市": "일본 후쿠오카현 기타큐슈시"}
# 옛 국가·[now …] 표기가 든 원문은 번역이 자주 틀려 이번 판에서 뺀다 (다음 GPU 판에서 현재 지명 기준으로 다시)
HIST = re.compile(r"\[|\(now|obecnie|USSR|SSR|SFSR|Soviet|Yugoslav|Czechoslovakia|Empire|Kingdom of|Protectorate|Mandate|"
                  r"Presidency|German Democratic|GDR|West[- ]Germany|East Germany|Manchukuo|Austria-Hungary|Palestine|Rosja|"
                  r"ZSRR|British (India|Burma|Guiana)|Territory of|Dahomey|Upper Volta|Swaziland|Socialist Republic|"
                  r"People's Republic|Romanian SR", re.I)
# R858: R856 옛 지명 결과 중 틀린 것 (원문 앞부분 → 한글). 222개 전수 확인
R856_FIX = [("Landstuhl", "독일 라인란트팔츠주 란트슈툴"), ("Aden, Aden Colony", "예멘 아덴"), ("Algiers", "알제리 알제"),
            ("Ausburg", "독일 바이에른주 아우크스부르크"), ("Berdiansk", "우크라이나 자포리자주 베르댠스크"),
            ("Bielefeld", "독일 빌레펠트"), ("Bogorodsk, Gorkovskaya", "러시아 니즈니노브고로드주 보고로츠크"),
            ("Boulogne-Billancourt", "프랑스 오드센주 불로뉴비양쿠르"), ("Cheongju", "대한민국 충청북도 청주"),
            ("Darjeeling", "인도 웨스트벵골주 다르질링"), ("Dacca", "방글라데시 다카"), ("Gelnhausen", "독일 겔른하우젠"),
            ("Gentilly", "프랑스 발드마른주 장티이"), ("Gothenburg", "스웨덴 예테보리"), ("Högsbo", "스웨덴 예테보리"),
            ("Johanneberg", "스웨덴 예테보리"), ("Idar-Oberstein", "독일 이다어오버슈타인"), ("Kassel", "독일 헤센주 카셀"),
            ("Kilju", "북한 함경북도 길주"), ("Kaepung", "북한 개성시 개풍군"), ("Nam, Incheon", "대한민국 인천 남동구"),
            ("Nanterre", "프랑스 오드센주 낭테르"), ("Neuilly-sur-Seine", "프랑스 오드센주 뇌이쉬르센"),
            ("Montreuil", "프랑스 센생드니주 몽트뢰유"), ("Pantin", "프랑스 센생드니주 팡탱"),
            ("Saint-Denis, Seine", "프랑스 센생드니주 생드니"), ("Saint-Mandé", "프랑스 발드마른주 생망데"),
            ("Sèvres", "프랑스 오드센주 세브르"), ("Prétot-Vicquemare", "프랑스 센마리팀주 프레토비크마르"),
            ("Príbram", "체코 프르지브람"), ("Pskov", "러시아 프스코프"), ("Pretoria", "남아프리카공화국 하우텡주 프리토리아"),
            ("Ouagadougou", "부르키나파소 와가두구"), ("Rakovník", "체코 라코브니크"), ("Čáslav", "체코 차슬라프"),
            ("Rožnov pod Radhoštěm", "체코 로주노프포드라드호슈템"), ("Srinagar", "인도 잠무 카슈미르 스리나가르"),
            ("Steinwehr", "폴란드 서포모제주 카미엔니야즈"), ("Swaziland, South Africa", "에스와티니"),
            ("Tallinn, Estonian SSR, USSR [now Harju", "에스토니아 하리우주 탈린"), ("Zeya", "러시아 아무르주 제야"),
            ("Łódź", "폴란드 우치"), ("Obersitzko", "폴란드 비엘코폴스카주 오브지츠코"),
            ("Pereslavl-Zalesskiy", "러시아 야로슬라블주 페레슬라블잘레스키"), ("Serpukhov", "러시아 모스크바주 세르푸호프"),
            ("Zagyvapálfalva", "헝가리 샬고터랴니"), ("Aumale", "알제리 수르엘고즐란"), ("Leningrad", "러시아 상트페테르부르크"),
            ("Madras", "인도 타밀나두주 첸나이"), ("Hasan Abdal", "파키스탄 펀자브주 하산압달"),
            ("Kreuzberg", "독일 베를린 크로이츠베르크"), ("Mexico City", "멕시코 멕시코시티"),
            ("Berlin, West Germany", "독일 베를린"), ("West Berlin", "독일 베를린"), ("Bombay", "인도 뭄바이"),
            ("Bogorodsk", "러시아 니즈니노브고로드주 보고로츠크"), ("Kiev", "우크라이나 키이우"),
            ("Krivoy Rog", "우크라이나 크리비리흐"), ("Odessa", "우크라이나 오데사")]
R856_HEAD = {"체코 공화국": "체코", "독일 연방공화국": "독일", "조지아 공화국": "조지아", "조선민주주의인민공화국": "북한"}


def r856_fix(s, ko):
    for k, v in R856_FIX:
        if s.startswith(k):
            return v
    for k, v in R856_HEAD.items():
        if ko.startswith(k + " ") or ko == k:
            ko = v + ko[len(k):]
    return ko.replace("키예프", "키이우")


PLACE_DROP = {"Columbia", "Municipal Borough of Barking", "Ceva", "Heroica Ciudad de Tlaxiaco"}
FOREIGN_R825 = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u0400-\u04ff\u0590-\u05ff"
                          r"\u0600-\u06ff\u0e00-\u0e7f\u0370-\u03ff]")


def clean_bio_r825(ko):
    """괄호 안의 원어 표기(한자·가나·키릴 등)만 지운다. 괄호 밖에 외국 문자가 남거나 너무 짧으면 '' (넣지 않음)."""
    def par(m):
        parts = [p.strip() for p in re.split(r"[,，、;]", m.group(1))]
        keep = [p for p in parts if p and not FOREIGN_R825.search(p)]
        return ("(" + ", ".join(keep) + ")") if keep else ""
    t = re.sub(r"[(（]([^()（）]*)[)）]", par, ko or "")
    t = re.sub(r"\s+([,.)])", r"\1", t)
    t = re.sub(r"[ \t]{2,}", " ", t).strip()
    if FOREIGN_R825.search(t) or len(t) < 10:
        return ""
    return t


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
    b5 = os.path.join(here, "bios_r825.db")
    if os.path.isfile(b5):
        n5 = d5 = 0
        for t, ko, src in sqlite3.connect(b5).execute("SELECT tmdb_id, ko, source FROM bio WHERE ok=1 AND ko<>''"):
            ko = clean_bio_r825(ko)
            if not ko:
                d5 += 1
                continue
            n5 += m.execute("UPDATE actors SET korean_biography=?, biography_source=?, updated_at=datetime('now') "
                            "WHERE tmdb_id=? AND (biography_source='none' OR COALESCE(korean_biography,'')='')",
                            (ko, src or "tmdb_translategemma12b", t)).rowcount
        print("R825 소개 채움", n5, "뺌", d5)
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
                ko = r856_fix(s, dedupe(ko))
                if ko and not FOREIGN.search(ko.replace("D.C.", "").replace("D.C", "")):
                    prow.append((s, ko))
                    n2 += 1
            print("R856 옛 지명", n2)
        m.execute("DROP TABLE IF EXISTS place_ko")
        m.execute("CREATE TABLE place_ko(src TEXT PRIMARY KEY, ko TEXT)")
        m.executemany("INSERT OR REPLACE INTO place_ko VALUES(?,?)", prow)
        print("R824 출생지", len(prow))
    m.execute("INSERT OR REPLACE INTO actor_master_meta(key,value) VALUES('built_by','R823 merge + R825 + R856')")
    m.commit()
    if m.execute("SELECT COUNT(*) FROM actors").fetchone()[0] != n0:
        raise SystemExit("배우 수가 바뀜")
    if m.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise SystemExit("무결성 실패")
    m.execute("ANALYZE"); m.commit(); m.execute("VACUUM"); m.close()
    print("끝", dst, os.path.getsize(dst))


if __name__ == "__main__":
    main()

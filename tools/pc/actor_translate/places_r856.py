"""R856: 옛 지명 출생지 다시 번역 (집 PC GPU). R824 에서 뺀 것들.

R824 는 "Moscow, RSFSR, USSR [now Russia]" 같은 옛 국가·[now …] 표기를 잘못 옮기는 일이 많아
R823 게시에서 뺐다 (merge_r823.py 의 HIST). 이번에는 번역하기 전에 현재 지명으로 바꿔서 보낸다.
    "Leningrad, USSR [now St. Petersburg, Russia]"  → "St. Petersburg, Russia"
    "Brno, Czechoslovakia [now Czech Republic]"      → "Brno, Czech Republic"
    "Tbilisi, Georgian SSR, USSR"                    → "Tbilisi, Georgia"
현재 지명을 확실히 알 수 없는 것(예: "Zagreb, Yugoslavia" 처럼 [now …] 가 없는 유고·체코슬로바키아)은 보내지 않는다.

입력: 게시 DB(retrans_master.db) 의 place_of_birth 중 HIST 에 걸리는 것
출력: places_r856.db  place(src PK, modern, ko, ok, cnt)   끝나면 places_r856_done.flag
합치기: merge_r823.py 가 places_r856.db 가 있으면 HIST 원문에 이 결과를 쓴다.

    python places_r856.py          실행
    python places_r856.py status   진행 상황
    python places_r856.py preview  번역 없이 현재 지명 바꾼 결과만 보기
"""
import os, re, sqlite3, sys, threading, time
from concurrent.futures import ThreadPoolExecutor

import bulk as B
import retrans_r821 as R
import places_r824 as P

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "places_r856.db")
DONE = os.path.join(HERE, "places_r856_done.flag")
WORKERS = int(os.environ.get("PLACE_WORKERS", "4"))

HIST = re.compile(r"\[|\(now|obecnie|USSR|SSR|SFSR|Soviet|Yugoslav|Czechoslovakia|Empire|Kingdom of|Protectorate|Mandate|"
                  r"Presidency|German Democratic|GDR|West[- ]Germany|East Germany|Manchukuo|Austria-Hungary|Palestine|Rosja|"
                  r"ZSRR|British (India|Burma|Guiana)|Territory of|Dahomey|Upper Volta|Swaziland|Socialist Republic|"
                  r"People's Republic|Romanian SR", re.I)

# [now …] 가 없을 때 바꿀 수 있는 옛 국가 (현재 나라가 하나로 정해지는 것만)
OLD = [
    (r"Russian (SFSR|S\.F\.S\.R\.)|RSFSR|Russian Empire|Rosja", "Russia"),
    (r"Ukrainian SSR", "Ukraine"), (r"Byelorussian SSR|Belorusskaya SSR|Belorussian SSR", "Belarus"),
    (r"Lithuanian SSR", "Lithuania"), (r"Latvian SSR", "Latvia"), (r"Estonian SSR", "Estonia"),
    (r"Georgian SSR|Georgia SSR", "Georgia"), (r"Armenian SSR", "Armenia"), (r"Azerbaijan SSR", "Azerbaijan"),
    (r"Kazakh SSR", "Kazakhstan"), (r"Uzbek SSR", "Uzbekistan"), (r"Tajik SSR", "Tajikistan"),
    (r"Moldavian SSR", "Moldova"), (r"Kirghiz SSR", "Kyrgyzstan"), (r"Turkmen SSR", "Turkmenistan"),
    (r"West[- ]Germany|East Germany|German Democratic Republic|GDR|German Empire|German Reich", "Germany"),
    (r"British India|Bengal Presidency, British India", "India"), (r"Empire of Japan", "Japan"),
    (r"Kingdom of Italy", "Italy"), (r"Kingdom of Hungary|Hungarian People's Republic", "Hungary"),
    (r"Socialist Republic of Romania|Romanian SR", "Romania"), (r"Kingdom of Iraq", "Iraq"),
    (r"French Protectorate in Morocco", "Morocco"), (r"British Burma|Burma", "Myanmar"),
    (r"British Guiana", "Guyana"), (r"Dahomey", "Benin"), (r"Republic of Upper Volta|Upper Volta", "Burkina Faso"),
    (r"Swaziland", "Eswatini"), (r"Territory of Hawaii", "Hawaii"),
]
COUNTRIES = {x.lower() for x in (
    "Russia", "Ukraine", "Belarus", "Lithuania", "Latvia", "Estonia", "Georgia", "Republic of Georgia", "Armenia",
    "Azerbaijan", "Kazakhstan", "Uzbekistan", "Tajikistan", "Moldova", "Kyrgyzstan", "Turkmenistan", "Germany",
    "Federal Republic of Germany", "Poland", "Czech Republic", "Czechia", "Slovakia", "Hungary", "Austria", "Romania",
    "Serbia", "Croatia", "Slovenia", "Bosnia and Herzegovina", "North Macedonia", "Macedonia", "Montenegro", "Kosovo",
    "Italy", "France", "Israel", "India", "Pakistan", "Bangladesh", "Myanmar", "Vietnam", "China", "Japan", "South Korea",
    "North Korea", "Morocco", "Algeria", "Tunisia", "Iraq", "Lebanon", "Syria", "Guyana", "Benin", "Burkina Faso",
    "Eswatini", "Zimbabwe", "Zambia", "Malawi", "Ghana", "Sri Lanka", "Indonesia", "Taiwan", "Ireland",
    "United Kingdom", "UK", "USA", "United States", "Finland", "Sweden", "Norway", "Denmark", "Greece", "Turkey",
)}
DROP_PARTS = re.compile(r"^(USSR|Soviet Union|U\.S\.S\.R\.|ZSRR)$", re.I)
UNSURE = re.compile(r"Yugoslav|Czechoslovakia|Austria-Hungary|Manchukuo|Palestine|Mandate|Protectorate of Bohemia", re.I)


def modern(src):
    """현재 지명으로 바꾼 영어 원문, 확실하지 않으면 None."""
    s = " ".join(str(src or "").replace("，", ",").split())
    m = re.search(r"[\[(]\s*(?:now|obecnie)\s+(?:in\s+)?([^\])}]+)[\])}]", s, re.I)
    if m:
        now = m.group(1).strip(" ,.")
        base = (s[:m.start()] + s[m.end():]).strip(" ,.")
        parts = [p.strip() for p in base.split(",") if p.strip()]
        if "," in now:                       # [now St. Petersburg, Russia] : 통째로 현재 지명
            first = now.split(",")[0].strip().lower()
            if parts and any(first in p.lower() for p in parts[1:]):
                return "%s, %s" % (parts[0], now)   # [now Hawaii, USA] : 도시는 그대로 두고 위를 바꿈
            return now
        if not parts:
            return now
        if now.lower() in COUNTRIES:
            return "%s, %s" % (parts[0], now)    # [now Czech Republic] : 도시 + 현재 나라
        rest = [p for p in parts[1:] if not HIST.search(p)]
        return ", ".join([now] + rest)          # [now Ho Chi Minh City] : 도시 이름이 바뀐 것
    if UNSURE.search(s):
        return None
    for pat, rep in OLD:
        s = re.sub(pat, rep, s, flags=re.I)
    parts = [p.strip() for p in s.split(",") if p.strip() and not DROP_PARTS.match(p.strip())]
    out = []
    for p in parts:                          # "Russia, Russia" 같은 반복 제거
        if not out or out[-1].lower() != p.lower():
            out.append(p)
    s = ", ".join(out)
    if HIST.search(s) or not s:
        return None
    return s


def db():
    d = sqlite3.connect(OUT, check_same_thread=False)
    d.execute("CREATE TABLE IF NOT EXISTS place(src TEXT PRIMARY KEY, modern TEXT, ko TEXT, ok INTEGER, cnt INTEGER)")
    return d


def rows():
    m = sqlite3.connect("file:%s?mode=ro" % R.master(), uri=True)
    got = m.execute("SELECT place_of_birth, COUNT(*) FROM actors WHERE TRIM(COALESCE(place_of_birth,''))<>'' "
                    "AND place_of_birth NOT GLOB '*[가-힣]*' GROUP BY place_of_birth ORDER BY 2 DESC").fetchall()
    return [(s, c) for s, c in got if HIST.search(s)]


def status():
    d = db()
    print("옛 지명:", d.execute("SELECT COUNT(*), SUM(ok=1), SUM(ok=0), SUM(CASE WHEN ok=1 THEN cnt END) FROM place").fetchone(),
          "(전체, 성공, 실패·건너뜀, 성공한 배우 수)")
    print("끝 표시:", os.path.exists(DONE))


def preview():
    for s, c in rows():
        print(c, "|", s, "→", modern(s))


def run():
    todo_all = rows()
    d = db()
    have = {r[0] for r in d.execute("SELECT src FROM place")}
    todo = [r for r in todo_all if r[0] not in have]
    log = P.log
    log("옛 지명 %d개, 남은 %d개" % (len(todo_all), len(todo)))
    if todo:
        B.gpu()
        B.keep_awake()
        B.ensure(P.MODEL)
        ask = P.ask_fn()
        lock = threading.Lock()
        n = [0]

        def one(row):
            src, cnt = row
            mod = modern(src)
            ko = None
            if mod:
                for temp in (0.0, 0.3):
                    try:
                        ko = P.good(mod, ask(mod, temp))
                    except Exception:
                        B.revive()
                        ko = None
                    if ko and "(" in ko:     # 현재 지명으로 보냈으니 괄호가 나오면 이상함
                        ko = None
                    if ko:
                        break
            with lock:
                d.execute("INSERT OR REPLACE INTO place VALUES(?,?,?,?,?)", (src, mod or "", ko or "", 1 if ko else 0, cnt))
                n[0] += 1
                if n[0] % 50 == 0 or n[0] == len(todo):
                    d.commit()
                    log("  %d / %d  예: %s → %s → %s" % (n[0], len(todo), src, mod, ko or "(실패·건너뜀)"))

        with ThreadPoolExecutor(WORKERS) as ex:
            list(ex.map(one, todo))
        d.commit()
    open(DONE, "w").close()
    log("끝")
    status()


if __name__ == "__main__":
    a = sys.argv[1:2]
    status() if a == ["status"] else preview() if a == ["preview"] else run()

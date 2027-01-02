"""배우 DB 에 없는 새 배우를 집 PC(GPU)에서 한꺼번에 만든다. 표준 라이브러리만 쓴다.

    python newactors.py run        처음부터 끝까지 (중단해도 다시 실행하면 이어서)
    python newactors.py status     진행 상황

입력: 같은 폴더의 missing_actors.json (오라클 Plex 라이브러리에서 뽑은, 배우 DB 에 없는 배우 이름·사진·작품)
결과: newactors.db (이 파일을 Claude 에게 주면 마스터 DB 에 합쳐 게시한다). 게시 DB 는 건드리지 않는다.

순서
 1. 찾기     TMDB 배우 검색. Plex 사진 파일명이 TMDB 사진과 같으면 확정,
             사진이 없으면 같은 이름 후보 중 Plex 작품(제목·연도)에 출연한 사람이 딱 한 명일 때만.
 2. 정보     TMDB 영어 소개·생일·출생지·다른 이름·외부 ID·한국어 이름, 출연작 한국어 제목
 3. 위키데이터 한국어 이름표·한국어 위키백과 제목
 4. 이름     근거(위키데이터·위키백과·TMDB 한국어 이름)가 없으면 gemma3:12b 로 외래어 표기
 5. 소개     translategemma:12b 로 번역 (bulk.py 와 같은 번역기·검사)
"""
import json, os, re, sqlite3, sys, time, unicodedata, urllib.parse
from concurrent.futures import ThreadPoolExecutor

import bulk as B
import translator as T

HERE = B.HERE
INPUT = os.path.join(HERE, "missing_actors.json")
OUT = os.path.join(HERE, "newactors.db")
BIO_MODEL = os.environ.get("BIO_MODEL", "translategemma:12b")
log = B.log


def norm(s):
    """대소문자·악센트·공백·문장부호를 뺀 비교용 문자열 (한글·한자·가나는 그대로)."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).lower()
    return re.sub(r"[\W_]+", "", s)


def db():
    d = sqlite3.connect(OUT)
    d.executescript("""
        CREATE TABLE IF NOT EXISTS want(name TEXT PRIMARY KEY, count INTEGER, thumb TEXT, works TEXT);
        CREATE TABLE IF NOT EXISTS found(name TEXT PRIMARY KEY, tmdb_id INTEGER, method TEXT);
        CREATE TABLE IF NOT EXISTS person(tmdb_id INTEGER PRIMARY KEY, data TEXT, ko_name TEXT, terms TEXT);
        CREATE TABLE IF NOT EXISTS wiki(tmdb_id INTEGER PRIMARY KEY, label TEXT, kowiki TEXT);
        CREATE TABLE IF NOT EXISTS names(tmdb_id INTEGER PRIMARY KEY, ko TEXT, how TEXT);
        CREATE TABLE IF NOT EXISTS bio(tmdb_id INTEGER PRIMARY KEY, ko TEXT, ok INTEGER, sec REAL, at TEXT);""")
    if not d.execute("SELECT COUNT(*) FROM want").fetchone()[0]:
        if not os.path.isfile(INPUT):
            fetch_input()
        rows = json.load(open(INPUT, encoding="utf-8"))
        d.executemany("INSERT OR IGNORE INTO want VALUES(?,?,?,?)",
                      [(r["name"], r["count"], r.get("thumb") or "", json.dumps(r["works"], ensure_ascii=False))
                       for r in rows if re.search("[A-Za-z]{2}", r["name"])])
        d.commit()
    return d


# missing_actors.json (2.5MB) 은 저장소에서 뺐다. 없으면 올렸던 커밋에서 한 번 받는다.
INPUT_URL = ("https://raw.githubusercontent.com/kmfly/kodiskin/157780ae9bcc/"
             "tools/pc/actor_translate/missing_actors.json")


def fetch_input():
    import urllib.request
    print("missing_actors.json 받는 중...")
    try:
        data = urllib.request.urlopen(INPUT_URL, timeout=120).read()
        json.loads(data.decode("utf-8"))
    except Exception as e:
        raise SystemExit("missing_actors.json 을 받지 못했습니다: %s" % e)
    with open(INPUT, "wb") as f:
        f.write(data)


def key():
    if not B.KEY:
        f = os.path.join(HERE, "tmdb_key.txt")
        saved = open(f, encoding="utf-8-sig").read().strip() if os.path.isfile(f) else ""
        B.KEY.append(os.environ.get("TMDB_API_KEY") or saved or input("TMDB API 키: ").strip())


def tmdb(path, lang="en-US", **extra):
    for n in range(4):
        try:
            q = urllib.parse.urlencode(dict(extra, language=lang, api_key=B.KEY[0]))
            return B.http("https://api.themoviedb.org/3%s?%s" % (path, q))
        except Exception as e:
            if "401" in str(e):
                raise SystemExit("TMDB 키가 틀렸습니다")
            if "404" in str(e):
                return {}
        time.sleep(2 * (n + 1))
    return None


# ------------------------------------------------------------------ 1. 찾기
def acted_in(pid, works):
    """Plex 작품(제목·원제·연도) 중 하나에 이 사람이 출연했나."""
    out = []
    for lang in ("ko-KR", "en-US"):
        c = tmdb("/person/%d/combined_credits" % pid, lang)
        if c is None:
            return None
        out += c.get("cast", [])
    titles = {}
    for c in out:
        y = (c.get("release_date") or c.get("first_air_date") or "")[:4]
        for t in (c.get("title"), c.get("name"), c.get("original_title"), c.get("original_name")):
            if t:
                titles.setdefault(norm(t), set()).add(y)
    for kind, title, original, year, _ in works:
        for t in (title, original):
            ys = titles.get(norm(t)) if t else None
            if ys is not None and (not year or any(y and abs(int(y) - int(year)) <= 1 for y in ys) or "" in ys):
                return True
    return False


def find_one(row):
    name, thumb, works = row[0], row[2], json.loads(row[3])
    r = tmdb("/search/person", query=name, include_adult="false")
    if r is None:
        return name, None, "error"
    cands = r.get("results", [])[:10]
    if thumb:
        for c in cands:
            if (c.get("profile_path") or "").lstrip("/") == thumb:
                return name, c["id"], "photo"
    same = [c for c in cands if norm(c.get("name")) == norm(name)][:5]
    hits = []
    for c in same:
        a = acted_in(c["id"], works)
        if a is None:
            return name, None, "error"
        if a:
            hits.append(c["id"])
    if len(hits) == 1:
        return name, hits[0], "work"
    return name, 0, "none" if not hits else "many"


def step_find(d, master_ids):
    left = d.execute("SELECT name, count, thumb, works FROM want WHERE name NOT IN (SELECT name FROM found) "
                     "ORDER BY count DESC").fetchall()
    log("1. TMDB 에서 배우 찾기", len(left))
    with ThreadPoolExecutor(8) as ex:
        for i, (name, pid, how) in enumerate(ex.map(find_one, left), 1):
            if pid is not None:
                # 이미 DB 에 있는 사람이면 번호는 남기고(나중에 Plex 이름을 별칭으로 추가) 새로 만들지 않는다
                d.execute("INSERT OR REPLACE INTO found VALUES(?,?,?)",
                          (name, pid, how if pid not in master_ids else "already_in_db"))
            if i % 500 == 0:
                d.commit()
                log("  %d / %d" % (i, len(left)))
    d.commit()
    for how, n in d.execute("SELECT method, COUNT(*) FROM found GROUP BY method"):
        log("  %s %d" % (how, n))


# ------------------------------------------------------------------ 2. 정보
def info_one(pid):
    p = tmdb("/person/%d" % pid, "en-US", append_to_response="external_ids,translations")
    if p is None:
        return pid, None, None
    terms = B.credit_terms(pid)
    return pid, p, terms


def step_info(d):
    ids = [r[0] for r in d.execute("SELECT DISTINCT tmdb_id FROM found WHERE tmdb_id > 0 AND method != 'already_in_db' "
                                   "AND tmdb_id NOT IN (SELECT tmdb_id FROM person)")]
    log("2. TMDB 배우 정보", len(ids))
    with ThreadPoolExecutor(8) as ex:
        for i, (pid, p, terms) in enumerate(ex.map(info_one, ids), 1):
            if p is None or terms is None:
                continue
            ko = ""
            for t in (p.get("translations") or {}).get("translations", []):
                if t.get("iso_639_1") == "ko":
                    ko = ((t.get("data") or {}).get("name") or "").strip()
            p.pop("translations", None)
            d.execute("INSERT OR REPLACE INTO person VALUES(?,?,?,?)", (pid, json.dumps(p, ensure_ascii=False),
                      ko if re.search("[가-힣]", ko) else "", json.dumps(terms, ensure_ascii=False)))
            if i % 500 == 0:
                d.commit()
                log("  %d / %d" % (i, len(ids)))
    d.commit()


# ------------------------------------------------------------------ 3. 위키데이터
def step_wiki(d):
    have = {r[0] for r in d.execute("SELECT tmdb_id FROM wiki")}
    rows = []
    for pid, data in d.execute("SELECT tmdb_id, data FROM person"):
        q = (json.loads(data).get("external_ids") or {}).get("wikidata_id") or ""
        if q.startswith("Q") and pid not in have:
            rows.append((pid, q))
    log("3. 위키데이터 이름", len(rows))
    for k in range(0, len(rows), 50):
        part = rows[k:k + 50]
        q = urllib.parse.urlencode({"action": "wbgetentities", "ids": "|".join(x[1] for x in part),
                                    "props": "labels|sitelinks", "languages": "ko", "sitefilter": "kowiki",
                                    "format": "json"})
        ent = None
        for n in range(8):
            try:
                ent = B.http("https://www.wikidata.org/w/api.php?" + q, timeout=60).get("entities", {})
                break
            except Exception as e:
                wait = 60 * (n + 1) if "429" in str(e) else 10
                log("  위키데이터 실패, %d초 뒤 다시: %s" % (wait, str(e)[:80]))
                time.sleep(wait)
        if ent is None:
            continue
        for pid, qid in part:
            e = ent.get(qid, {})
            d.execute("INSERT OR REPLACE INTO wiki VALUES(?,?,?)", (
                pid, e.get("labels", {}).get("ko", {}).get("value", ""),
                e.get("sitelinks", {}).get("kowiki", {}).get("title", "")))
        d.commit()
        time.sleep(1.5)


# ------------------------------------------------------------------ 4. 이름
def korean_born(p):
    return bool(re.search(r"Korea|Seoul|Busan|대한민국|서울|부산|한국", p.get("place_of_birth") or ""))


def good(x):
    return bool(x) and bool(re.search("[가-힣]", x)) and not re.search(r"[A-Za-z]|,", x)


def names_by_evidence(d):
    """위키백과·위키데이터·TMDB 의 한글 이름이 있으면 그것으로 정한다. 근거가 없는 사람을 돌려준다."""
    wiki = {p: (l, w) for p, l, w in d.execute("SELECT tmdb_id, label, kowiki FROM wiki")}
    done = {r[0] for r in d.execute("SELECT tmdb_id FROM names")}
    left = []
    for pid, data, ko in d.execute("SELECT tmdb_id, data, ko_name FROM person"):
        if pid in done:
            continue
        p = json.loads(data)
        label, kowiki = wiki.get(pid, ("", ""))
        ev = [re.sub(r"\s*\(.*\)$", "", x).strip() for x in (kowiki, label, ko) if x]
        ev = [x for x in ev if good(x)]
        if ev:
            d.execute("INSERT OR REPLACE INTO names VALUES(?,?,?)", (pid, ev[0], "evidence"))
        else:
            left.append((pid, p))
    d.commit()
    return left


def step_names(d):
    left = names_by_evidence(d)
    log("4. 이름: 근거로 정함 %d, 모델로 표기 %d" % (
        d.execute("SELECT COUNT(*) FROM names WHERE how='evidence'").fetchone()[0], len(left)))
    lim = int(os.environ.get("NAME_LIMIT", "0") or 0)    # R812: 오라클은 한 번에 몇 명만
    if lim and len(left) > lim:
        log("  이번에는 %d명만 (나머지는 다음 실행)" % lim)
        left = left[:lim]
    if not left:
        return
    B.ensure(B.NAME_MODEL)
    for i, (pid, p) in enumerate(left, 1):
        on = p.get("name") or ""
        other = ", ".join(a for a in (p.get("also_known_as") or []) if not re.search("[가-힣]", a))[:200]

        def one():
            for temperature in (0, 0.3, 0.6):
                body = {"model": B.NAME_MODEL, "stream": False, "think": False,
                        "messages": [{"role": "user", "content": B.NAME_PROMPT % (on, p.get("place_of_birth") or "-", other or "-")}],
                        "options": {"temperature": temperature, "num_ctx": 1024, "num_predict": 40}}
                out = B.http(B.OLLAMA + "/api/chat", body, timeout=300)["message"]["content"]
                out = re.sub(r"<think>.*?</think>", "", out, flags=re.S).strip().strip('"*').splitlines()
                out = out[0].strip() if out else ""
                if out and re.fullmatch(r"[가-힣A-Z. \-·]+", out) and re.search("[가-힣]", out):
                    return out
            return ""
        out = B.safe(one, pid)
        if out is None:
            continue
        # 한국 태생인데 근거가 없으면 로마자에서 옮긴 이름이 틀리기 쉽다 → 표시만 해 두고 나중에 확인
        d.execute("INSERT OR REPLACE INTO names VALUES(?,?,?)",
                  (pid, out, "model_korean_born" if korean_born(p) else "model"))
        if i % 200 == 0 or i == len(left):
            d.commit()
            log("  이름 %d / %d" % (i, len(left)))
    d.commit()


# ------------------------------------------------------------------ 5. 소개
def step_bios(d):
    B.ensure(BIO_MODEL)
    ask = B.asker(BIO_MODEL)
    names = dict(d.execute("SELECT tmdb_id, ko FROM names"))
    left = []
    for pid, data, terms in d.execute("SELECT tmdb_id, data, terms FROM person "
                                      "WHERE tmdb_id NOT IN (SELECT tmdb_id FROM bio WHERE ok=1)"):
        p = json.loads(data)
        if T.clean(p.get("biography") or ""):
            left.append((pid, p, json.loads(terms or "{}")))
    lim = int(os.environ.get("BIO_LIMIT", "0") or 0)     # R812: 오라클은 한 번에 몇 명만
    if lim and len(left) > lim:
        left = left[:lim]
    log("5. 소개 번역", len(left), "(Ctrl+C 로 멈춰도 다음에 이어서)")
    start, fails = time.time(), 0
    for i, (pid, p, terms) in enumerate(left, 1):
        def one():
            t = time.time()
            out = T.translate_bio(p.get("biography") or "", ask, p.get("name") or "", names.get(pid, ""), terms)
            return out, time.time() - t
        r = B.safe(one, pid)
        if r is None:
            continue
        out, sec = r
        fails += 0 if out else 1
        d.execute("INSERT OR REPLACE INTO bio VALUES(?,?,?,?,datetime('now'))", (pid, out or "", 1 if out else 0, sec))
        d.commit()
        if i % 10 == 0 or i == len(left):
            per = (time.time() - start) / i
            log("  %d / %d  실패 %d  평균 %.1f초  남은 시간 약 %.1f시간" % (
                i, len(left), fails, per, per * (len(left) - i) / 3600))


# ------------------------------------------------------------------ 명령
def run():
    B.gpu()
    B.revive()
    B.keep_awake()
    key()
    d = db()
    m = B.master()
    master_ids = {r[0] for r in m.execute("SELECT tmdb_id FROM actors")}
    step_find(d, master_ids)
    step_info(d)
    step_wiki(d)
    step_names(d)
    step_bios(d)
    open(os.path.join(HERE, "newactors_done.flag"), "w").write(time.strftime("%Y-%m-%d %H:%M"))
    log("전부 끝남. newactors.db 를 Claude 에게 주세요.")
    status()


def status():
    d = db()
    log("대상 이름", d.execute("SELECT COUNT(*) FROM want").fetchone()[0])
    for how, n in d.execute("SELECT method, COUNT(*) FROM found GROUP BY method"):
        log("  찾기 %s %d" % (how, n))
    log("  배우 정보", d.execute("SELECT COUNT(*) FROM person").fetchone()[0])
    log("  위키데이터", d.execute("SELECT COUNT(*) FROM wiki").fetchone()[0])
    for how, n in d.execute("SELECT how, COUNT(*) FROM names GROUP BY how"):
        log("  이름 %s %d" % (how, n))
    for ok, n, sec in d.execute("SELECT ok, COUNT(*), AVG(sec) FROM bio GROUP BY ok"):
        log("  소개 %s %d (평균 %.1f초)" % ("성공" if ok else "실패", n, sec or 0))


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["run"]:
            run()
        elif sys.argv[1:] == ["status"]:
            status()
        else:
            print(__doc__)
    except KeyboardInterrupt:
        log("멈춤. 다시 실행하면 이어서 합니다.")

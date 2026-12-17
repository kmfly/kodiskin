"""집 PC(GPU)에서 배우 소개를 한꺼번에 번역한다. 표준 라이브러리만 쓴다.

    python bulk.py compare 모델1 모델2 ...   같은 배우 10명을 모델마다 번역해 compare.html 로 비교
    python bulk.py run 모델                   보류 + 불량 번역을 모두 번역 (중단해도 이어서)
    python bulk.py run 모델 --all             위 것을 먼저 하고, 나머지 기존 번역도 전부 다시
    python bulk.py finish 모델                실패한 소개 재번역, 빠진 위키데이터 보충, 모델의 이름 후보 추가
    python bulk.py status                     진행 상황

TMDB 키는 같은 폴더의 tmdb_key.txt, 환경변수 TMDB_API_KEY, 실행 때 입력 순으로 찾는다.
결과는 results.db 에만 쓴다. 게시 DB 는 건드리지 않는다.
"""
import getpass, hashlib, html, json, os, re, sqlite3, subprocess, sys, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor

import translator as T

HERE = os.path.dirname(os.path.abspath(__file__))
MASTER = os.path.join(HERE, "actor_ko_master.db")
RESULTS = os.path.join(HERE, "results.db")
OLLAMA = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
MANIFEST = "https://raw.githubusercontent.com/kmfly/kodiskin/master/Plexkm.KM/actor/manifest.json"
SAMPLE = [164094, 517, 1224828, 20449, 81821, 1258548, 54246, 70696, 237048, 52762]
GENERAL = ("Translate the following English biography of an actor into natural, accurate Korean. "
           "Write people's names in Korean Hangul. Do not add, remove or guess any facts. "
           "Output only the Korean translation.\n\n")

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


UA = "PKM-actor-db/1.0 (https://github.com/kmfly/kodiskin)"


def http(url, data=None, timeout=120):
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data is not None else None,
                                 headers={"User-Agent": UA, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
    return body if url.endswith(".db") else json.loads(body.decode("utf-8"))


# ------------------------------------------------------------------ 준비
def gpu():
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
                             capture_output=True, text=True, timeout=20).stdout.strip()
        log("GPU:", out or "확인 안 됨")
    except Exception:
        log("GPU: nvidia-smi 없음")


def master():
    man = http(MANIFEST)["actor"]
    if os.path.isfile(MASTER) and hashlib.sha256(open(MASTER, "rb").read()).hexdigest() == man["sha256"]:
        return sqlite3.connect(MASTER)
    log("배우 DB 내려받기 (%d명)" % man["actors"])
    body = http(man["url"], timeout=900)
    if hashlib.sha256(body).hexdigest() != man["sha256"]:
        raise SystemExit("내려받은 DB 가 manifest 와 다릅니다")
    with open(MASTER, "wb") as f:
        f.write(body)
    return sqlite3.connect(MASTER)


def results():
    db = sqlite3.connect(RESULTS)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS en(tmdb_id INTEGER PRIMARY KEY, text TEXT);
        CREATE TABLE IF NOT EXISTS terms(tmdb_id INTEGER PRIMARY KEY, map TEXT);
        CREATE TABLE IF NOT EXISTS aka(tmdb_id INTEGER PRIMARY KEY, names TEXT);
        CREATE TABLE IF NOT EXISTS names(tmdb_id INTEGER, model TEXT, ko TEXT, PRIMARY KEY(tmdb_id, model));
        CREATE TABLE IF NOT EXISTS wiki(tmdb_id INTEGER PRIMARY KEY, label TEXT, kowiki TEXT);
        CREATE TABLE IF NOT EXISTS todo(tmdb_id INTEGER PRIMARY KEY, reason TEXT);
        CREATE TABLE IF NOT EXISTS bio(tmdb_id INTEGER, model TEXT, ko TEXT, ok INTEGER, sec REAL,
                                       at TEXT, PRIMARY KEY(tmdb_id, model));""")
    return db


KEY = []


def tmdb_get(path, lang):
    for n in range(4):
        try:
            q = urllib.parse.urlencode({"language": lang, "api_key": KEY[0]})
            return http("https://api.themoviedb.org/3%s?%s" % (path, q))
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise SystemExit("TMDB 키가 틀렸습니다")
            if e.code == 404:
                return {}
        except Exception:
            pass
        time.sleep(2 * (n + 1))
    return None


def credit_terms(pid):
    """출연작의 영어 제목 → TMDB 한국어 제목."""
    en, ko = tmdb_get("/person/%d/combined_credits" % pid, "en-US"), tmdb_get("/person/%d/combined_credits" % pid, "ko-KR")
    if en is None or ko is None:
        return None
    kot = {}
    for c in ko.get("cast", []) + ko.get("crew", []):
        kot[(c.get("media_type"), c.get("id"))] = c.get("title") or c.get("name") or ""
    out = {}
    for c in en.get("cast", []) + en.get("crew", []):
        e = (c.get("title") or c.get("name") or "").strip()
        k = kot.get((c.get("media_type"), c.get("id")), "").strip()
        if len(e) >= 4 and k and k != e and re.search("[가-힣]", k):
            out[e] = k
    return out


def tmdb_en(ids, res):
    have = {r[0] for r in res.execute("SELECT tmdb_id FROM en WHERE tmdb_id IN (SELECT tmdb_id FROM terms) "
                                      "AND tmdb_id IN (SELECT tmdb_id FROM aka)")}
    need = [i for i in ids if i not in have]
    if not need:
        return
    if not KEY:
        f = os.path.join(HERE, "tmdb_key.txt")
        saved = open(f, encoding="utf-8-sig").read().strip() if os.path.isfile(f) else ""
        KEY.append(os.environ.get("TMDB_API_KEY") or saved or getpass.getpass("TMDB API 키 (화면에 안 보임): ").strip())
    log("TMDB 영어 소개·출연작 제목 받기", len(need))

    def one(pid):
        p = tmdb_get("/person/%d" % pid, "en-US")
        return pid, p, credit_terms(pid)

    with ThreadPoolExecutor(8) as ex:
        for i, (pid, p, terms) in enumerate(ex.map(one, need), 1):
            text = None if p is None else str(p.get("biography") or "")
            if text is not None and terms is not None:
                res.execute("INSERT OR REPLACE INTO aka VALUES(?,?)", (pid, json.dumps(
                    {"aka": p.get("also_known_as") or [], "birth": p.get("place_of_birth") or ""}, ensure_ascii=False)))
                res.execute("INSERT OR REPLACE INTO en VALUES(?,?)", (pid, text))
                res.execute("INSERT OR REPLACE INTO terms VALUES(?,?)", (pid, json.dumps(terms, ensure_ascii=False)))
            if i % 500 == 0:
                res.commit()
                log("  %d / %d" % (i, len(need)))
    res.commit()


# ------------------------------------------------------------------ 번역 모델
def keep_awake():
    """실행하는 동안 Windows 가 절전으로 들어가지 않게 한다 (화면은 꺼져도 됨)."""
    try:
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)
        log("실행하는 동안 절전 막음")
    except Exception:
        pass


def ollama_alive():
    try:
        http(OLLAMA + "/api/tags", timeout=10)
        return True
    except Exception:
        return False


def revive():
    """번역기가 죽었으면 다시 켠다."""
    if ollama_alive():
        return
    log("번역기 응답 없음, 다시 켜기")
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        subprocess.Popen(["ollama", "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=flags)
    except Exception as e:
        log("번역기 켜기 실패:", e)
    for _ in range(12):
        time.sleep(5)
        if ollama_alive():
            log("번역기 다시 켜짐")
            return


def ensure(model):
    names = {m["name"] for m in http(OLLAMA + "/api/tags").get("models", [])}
    if model not in names and model + ":latest" not in names:
        log("모델 내려받기", model, "(처음 한 번, 몇 GB)")
        http(OLLAMA + "/api/pull", {"model": model, "stream": False}, timeout=7200)


def asker(model):
    special = model.startswith("translategemma")

    def ask(text, temperature):
        body = {"model": model, "stream": False, "think": False,
                "messages": [{"role": "user", "content": (T.PROMPT if special else GENERAL) + text}],
                "options": {"temperature": temperature, "num_ctx": 4096, "num_predict": 2000}}
        out = http(OLLAMA + "/api/chat", body, timeout=1800)["message"]["content"]
        return re.sub(r"<think>.*?</think>", "", out, flags=re.S).strip()
    return ask


def translate(pid, model, ask, m, res):
    en = res.execute("SELECT text FROM en WHERE tmdb_id=?", (pid,)).fetchone()
    on, ko = m.execute("SELECT original_name, korean_name FROM actors WHERE tmdb_id=?", (pid,)).fetchone()
    terms = res.execute("SELECT map FROM terms WHERE tmdb_id=?", (pid,)).fetchone()
    t = time.time()
    out = T.translate_bio(en[0] if en else "", ask, on, ko, json.loads(terms[0]) if terms else {})
    sec = time.time() - t
    res.execute("INSERT OR REPLACE INTO bio VALUES(?,?,?,?,?,datetime('now'))",
                (pid, model, out or "", 1 if out else 0, sec))
    res.commit()
    return on, ko, out, sec


# ------------------------------------------------------------------ 명령
def compare(models):
    gpu()
    m, res = master(), results()
    tmdb_en(SAMPLE, res)
    for model in models:
        ensure(model)
        ask, total = asker(model), 0
        for pid in SAMPLE:
            on, ko, out, sec = translate(pid, model, ask, m, res)
            total += sec
            log("%-22s %-28s %5.0f초 %s" % (model, on, sec, "" if out else "실패"))
        log(model, "%d명 합계 %.0f초" % (len(SAMPLE), total))
    rows = []
    for pid in SAMPLE:
        on, ko = m.execute("SELECT original_name, korean_name FROM actors WHERE tmdb_id=?", (pid,)).fetchone()
        en = res.execute("SELECT text FROM en WHERE tmdb_id=?", (pid,)).fetchone()[0]
        old = m.execute("SELECT korean_biography FROM actors WHERE tmdb_id=?", (pid,)).fetchone()[0]
        cells = ["<td><b>영어 원문</b><p>%s</p></td>" % html.escape(T.clean(en)).replace("\n", "<br>"),
                 "<td><b>지금 DB</b><p>%s</p></td>" % html.escape(old or "").replace("\n", "<br>")]
        for model in models:
            r = res.execute("SELECT ko, sec FROM bio WHERE tmdb_id=? AND model=?", (pid, model)).fetchone()
            cells.append("<td><b>%s</b> (%.0f초)<p>%s</p></td>" % (
                html.escape(model), r[1], html.escape(r[0] or "실패").replace("\n", "<br>")))
        rows.append("<h2>%s · %s</h2><table><tr>%s</tr></table>" % (html.escape(on), html.escape(ko), "".join(cells)))
    page = ("<meta charset=utf-8><style>body{font-family:sans-serif;margin:20px}table{border-collapse:collapse;"
            "width:100%}td{vertical-align:top;border:1px solid #ccc;padding:8px;width:" + str(100 // (len(models) + 2)) +
            "%;font-size:14px;line-height:1.5}</style><h1>배우 소개 번역 비교</h1>" + "".join(rows))
    path = os.path.join(HERE, "compare.html")
    open(path, "w", encoding="utf-8").write(page)
    log("비교 결과:", path)


def add_new_bios(m, res):
    """예전에 소개가 없던 배우 중 지금 TMDB 에 영어 소개가 생긴 배우."""
    ids = [r[0] for r in m.execute("SELECT tmdb_id FROM actors WHERE biography_source='none'")]
    tmdb_en(ids, res)
    en = dict(res.execute("SELECT tmdb_id, text FROM en"))
    new = [(pid, "새 소개") for pid in ids if T.clean(en.get(pid) or "")]
    res.executemany("INSERT OR IGNORE INTO todo VALUES(?,?)", new)
    res.commit()
    log("소개 없던 배우 %d명 중 지금 영어 소개가 있는 배우 %d명" % (len(ids), len(new)))


def plan(m, res, everything=False):
    """번역할 배우: 보류 전부 + 기존 translategemma 번역 중 불량 (+ everything 이면 나머지 전부, 새로 생긴 소개)."""
    if everything and not res.execute("SELECT COUNT(*) FROM todo WHERE reason='새 소개'").fetchone()[0]:
        done = res.execute("SELECT COUNT(*) FROM todo").fetchone()[0]
        if done:
            add_new_bios(m, res)
    if res.execute("SELECT COUNT(*) FROM todo").fetchone()[0]:
        if everything:
            rest = [(r[0], "전체 재번역") for r in m.execute(
                "SELECT tmdb_id FROM actors WHERE biography_source='tmdb_en_translategemma'")]
            tmdb_en([r[0] for r in rest], res)
            res.executemany("INSERT OR IGNORE INTO todo VALUES(?,?)", rest)
            res.commit()
            log("번역할 배우", res.execute("SELECT COUNT(*) FROM todo").fetchone()[0])
        return
    deferred = [r[0] for r in m.execute("SELECT tmdb_id FROM actors WHERE biography_source='deferred'")]
    old = m.execute("SELECT tmdb_id, korean_biography FROM actors "
                    "WHERE biography_source='tmdb_en_translategemma'").fetchall()
    tmdb_en(deferred + [r[0] for r in old], res)
    en = dict(res.execute("SELECT tmdb_id, text FROM en"))
    todo = [(pid, "보류") for pid in deferred]
    for pid, ko in old:
        why = T.problem(T.clean(en.get(pid) or ""), ko)
        if why:
            todo.append((pid, why))
    if everything:
        picked = {pid for pid, _ in todo}
        todo += [(pid, "전체 재번역") for pid, _ in old if pid not in picked]
    res.executemany("INSERT OR REPLACE INTO todo VALUES(?,?)", todo)
    res.commit()
    if everything:
        add_new_bios(m, res)
        todo = res.execute("SELECT tmdb_id, reason FROM todo").fetchall()
    count = {}
    for _, why in todo:
        count[why] = count.get(why, 0) + 1
    log("번역할 배우", len(todo), count)


def run(model, everything=False):
    gpu()
    revive()
    m, res = master(), results()
    plan(m, res, everything)
    tmdb_en([r[0] for r in res.execute("SELECT tmdb_id FROM todo")], res)  # 지난번에 못 받은 것
    ensure(model)
    ask = asker(model)
    left = [r[0] for r in res.execute(
        "SELECT tmdb_id FROM todo WHERE tmdb_id NOT IN (SELECT tmdb_id FROM bio WHERE model=? AND ok=1) "
        "ORDER BY CASE reason WHEN '보류' THEN 0 WHEN '새 소개' THEN 1 WHEN '전체 재번역' THEN 3 ELSE 2 END, tmdb_id", (model,))]
    log("남은 배우", len(left), "(Ctrl+C 로 멈춰도 다음에 이어서)")
    keep_awake()
    start, fails = time.time(), 0
    for i, pid in enumerate(left, 1):
        r = safe(lambda: translate(pid, model, ask, m, res), pid)
        out = r[2] if r else None
        fails += 0 if out else 1
        if i % 10 == 0 or i == len(left):
            per = (time.time() - start) / i
            log("%d / %d  실패 %d  평균 %.1f초  남은 시간 약 %.1f시간" % (i, len(left), fails, per,
                                                                 per * (len(left) - i) / 3600))
    name_check(model, ask, m, res)
    open(os.path.join(HERE, "done.flag"), "w").write(time.strftime("%Y-%m-%d %H:%M"))
    log("전부 끝남")
    status()


def safe(fn, pid):
    """오류가 나면 간격을 늘려 5번 다시. 그래도 안 되면 None (다음 실행 때 다시)."""
    for attempt in range(5):
        try:
            return fn()
        except KeyboardInterrupt:
            raise
        except Exception as e:
            wait = 30 * (attempt + 1)
            log("오류 (배우 %d, %d번째): %s — %d초 뒤 다시" % (pid, attempt + 1, str(e)[:150], wait))
            time.sleep(wait)
            revive()
    log("배우 %d 건너뜀 (계속 오류)" % pid)
    return None


NAME_MODEL = os.environ.get("NAME_MODEL", "gemma3:12b")
NAME_PROMPT = ("You transliterate foreign actors' names into Korean Hangul for a Korean movie database. "
               "Follow the official Korean loanword orthography (외래어 표기법) for the person's language, and use "
               "the spelling Korean media commonly use if one exists. Keep initials as Latin letters (e.g. 'D.'). "
               "Answer with the Korean name only, on one line.\n\nName: %s\nBirthplace: %s\nOther names: %s")


def norm(name):
    return re.sub(r"[\s\-·・.,'‧]", "", name or "")


def wikidata_labels(m, res):
    """위키데이터의 한국어 이름표와 한국어 위키백과 문서 제목."""
    have = {r[0] for r in res.execute("SELECT tmdb_id FROM wiki")}
    rows = [(pid, q) for pid, q in m.execute("SELECT tmdb_id, wikidata_id FROM actors WHERE wikidata_id LIKE 'Q%'")
            if pid not in have]
    log("위키데이터 이름 받기", len(rows))
    for k in range(0, len(rows), 50):
        part = rows[k:k + 50]
        q = urllib.parse.urlencode({"action": "wbgetentities", "ids": "|".join(x[1] for x in part),
                                    "props": "labels|sitelinks", "languages": "ko", "sitefilter": "kowiki",
                                    "format": "json"})
        ent = None
        for n in range(8):
            try:
                ent = http("https://www.wikidata.org/w/api.php?" + q, timeout=60).get("entities", {})
                break
            except Exception as e:
                wait = 60 * (n + 1) if "429" in str(e) else 10
                log("위키데이터 실패, %d초 뒤 다시: %s" % (wait, str(e)[:80]))
                time.sleep(wait)
        if ent is None:
            continue
        for pid, qid in part:
            e = ent.get(qid, {})
            res.execute("INSERT OR REPLACE INTO wiki VALUES(?,?,?)", (
                pid, e.get("labels", {}).get("ko", {}).get("value", ""),
                e.get("sitelinks", {}).get("kowiki", {}).get("title", "")))
        if k % 2500 == 0:
            res.commit()
            log("  위키데이터 %d / %d" % (k, len(rows)))
        time.sleep(1.5)
    res.commit()


def name_check(model, ask, m, res):
    """한글 이름 점검 자료. DB 는 바꾸지 않는다 (소개에 DB 이름이 그대로 들어가 있어 나중에 이름만 고칠 수 있다).
    DB 이름이 위키데이터·한국어 위키백과·TMDB 다른 이름 중 하나와 같으면 확인된 것으로 보고,
    아니면 NAME_MODEL 에게 외래어 표기법으로 옮기게 해 저장한다."""
    tmdb_en([r[0] for r in m.execute("SELECT tmdb_id FROM actors")], res)
    wikidata_labels(m, res)
    info = {pid: json.loads(a) for pid, a in res.execute("SELECT tmdb_id, names FROM aka")}
    wiki = {pid: (l, w) for pid, l, w in res.execute("SELECT tmdb_id, label, kowiki FROM wiki")}
    done = {r[0] for r in res.execute("SELECT tmdb_id FROM names WHERE model=?", (NAME_MODEL,))}
    left, ok = [], 0
    for pid, on, ko in m.execute("SELECT tmdb_id, original_name, korean_name FROM actors"):
        d = info.get(pid, {})
        aka = d.get("aka", []) if isinstance(d, dict) else d
        known = {norm(a) for a in aka if re.search("[가-힣]", a)}
        known |= {norm(re.sub(r"\s*\(.*\)$", "", x)) for x in wiki.get(pid, ()) if x}
        if norm(ko) in known:
            ok += 1
        elif on and pid not in done:
            left.append((pid, on, d.get("birth", "") if isinstance(d, dict) else "",
                         ", ".join(a for a in aka if not re.search("[가-힣]", a))[:200]))
    log("이름: 확인됨 %d, 모델로 점검 %d" % (ok, len(left)))
    if not left:
        return
    ensure(NAME_MODEL)
    for i, (pid, on, birth, other) in enumerate(left, 1):
        def one():
            for temperature in (0, 0.3, 0.6):
                body = {"model": NAME_MODEL, "stream": False, "think": False,
                        "messages": [{"role": "user", "content": NAME_PROMPT % (on, birth or "-", other or "-")}],
                        "options": {"temperature": temperature, "num_ctx": 1024, "num_predict": 40}}
                out = http(OLLAMA + "/api/chat", body, timeout=300)["message"]["content"]
                out = re.sub(r"<think>.*?</think>", "", out, flags=re.S).strip().strip('"*').splitlines()
                out = out[0].strip() if out else ""
                if out and re.fullmatch(r"[가-힣A-Z. \-·]+", out) and re.search("[가-힣]", out):
                    return out
            return ""
        out = safe(one, pid)
        if out is None:
            continue
        res.execute("INSERT OR REPLACE INTO names VALUES(?,?,?)", (pid, NAME_MODEL, out))
        if i % 200 == 0 or i == len(left):
            res.commit()
            log("이름 %d / %d" % (i, len(left)))
    res.commit()


def finish(model):
    """밤 작업 뒤 마무리: 실패 소개 재번역 → 빠진 위키데이터 → 이름 후보 두 번째 모델."""
    gpu()
    revive()
    keep_awake()
    m, res = master(), results()
    ensure(model)
    ask = asker(model)
    fails = [r[0] for r in res.execute("SELECT tmdb_id FROM bio WHERE model=? AND ok=0", (model,))]
    log("실패한 소개 다시 (더 잘게 나눔)", len(fails))
    T.CHUNK = 300
    fixed = 0
    for i, pid in enumerate(fails, 1):
        r = safe(lambda: translate(pid, model, ask, m, res), pid)
        fixed += 1 if r and r[2] else 0
        if i % 20 == 0 or i == len(fails):
            log("  %d / %d, 성공 %d" % (i, len(fails), fixed))
    T.CHUNK = 700
    wikidata_labels(m, res)
    left = [(p, on) for p, on in m.execute("SELECT tmdb_id, original_name FROM actors")
            if res.execute("SELECT 1 FROM names WHERE tmdb_id=? AND model=?", (p, NAME_MODEL)).fetchone()
            and not res.execute("SELECT 1 FROM names WHERE tmdb_id=? AND model=?", (p, model)).fetchone()]
    log("이름 후보 (%s)" % model, len(left))
    for i, (pid, on) in enumerate(left, 1):
        out = safe(lambda: ask(on, 0), pid)
        if out is None:
            continue
        out = out.strip().strip('"*').splitlines()
        out = out[0].strip() if out else ""
        res.execute("INSERT OR REPLACE INTO names VALUES(?,?,?)", (pid, model, out))
        if i % 200 == 0 or i == len(left):
            res.commit()
            log("이름 %d / %d" % (i, len(left)))
    res.commit()
    open(os.path.join(HERE, "finish.flag"), "w").write(time.strftime("%Y-%m-%d %H:%M"))
    log("마무리 끝남")
    status()


def status():
    res = results()
    log("번역할 배우", res.execute("SELECT COUNT(*) FROM todo").fetchone()[0])
    for reason, n in res.execute("SELECT reason, COUNT(*) FROM todo GROUP BY reason"):
        log("  %s %d" % (reason, n))
    for model, ok, bad, sec in res.execute("SELECT model, SUM(ok), SUM(1-ok), AVG(sec) FROM bio GROUP BY model"):
        log("  %s: 성공 %d, 실패 %d, 평균 %.1f초" % (model, ok, bad, sec))
    log("  위키데이터 이름", res.execute("SELECT COUNT(*) FROM wiki").fetchone()[0])
    for model, n in res.execute("SELECT model, COUNT(*) FROM names GROUP BY model"):
        log("  %s: 이름 점검 %d" % (model, n))


def main():
    a = sys.argv[1:]
    if a[:1] == ["compare"] and len(a) > 1:
        compare(a[1:])
    elif a[:1] == ["run"] and len(a) in (2, 3) and a[2:] in ([], ["--all"]):
        run(a[1], a[2:] == ["--all"])
    elif a[:1] == ["finish"] and len(a) == 2:
        finish(a[1])
    elif a[:1] == ["status"]:
        status()
    else:
        print(__doc__)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("멈춤. 다시 실행하면 이어서 합니다.")

"""집 PC(GPU)에서 배우 소개를 한꺼번에 번역한다. 표준 라이브러리만 쓴다.

    python bulk.py compare 모델1 모델2 ...   같은 배우 10명을 모델마다 번역해 compare.html 로 비교
    python bulk.py run 모델                   보류 + 불량 번역을 모두 번역 (중단해도 이어서)
    python bulk.py run 모델 --all             위 것을 먼저 하고, 나머지 기존 번역도 전부 다시
    python bulk.py status                     진행 상황

TMDB 키는 환경변수 TMDB_API_KEY 나 실행 때 입력. 파일에 저장하지 않는다.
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


def http(url, data=None, timeout=120):
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data is not None else None,
                                 headers={"User-Agent": "pkm-actor-translate", "Content-Type": "application/json"})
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
    have = {r[0] for r in res.execute("SELECT tmdb_id FROM en WHERE tmdb_id IN (SELECT tmdb_id FROM terms)")}
    need = [i for i in ids if i not in have]
    if not need:
        return
    if not KEY:
        KEY.append(os.environ.get("TMDB_API_KEY") or getpass.getpass("TMDB API 키 (화면에 안 보임): ").strip())
    log("TMDB 영어 소개·출연작 제목 받기", len(need))

    def one(pid):
        p = tmdb_get("/person/%d" % pid, "en-US")
        return pid, (None if p is None else str(p.get("biography") or "")), credit_terms(pid)

    with ThreadPoolExecutor(8) as ex:
        for i, (pid, text, terms) in enumerate(ex.map(one, need), 1):
            if text is not None and terms is not None:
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


def plan(m, res, everything=False):
    """번역할 배우: 보류 전부 + 기존 translategemma 번역 중 불량 (+ everything 이면 나머지 전부)."""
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
        "ORDER BY CASE reason WHEN '보류' THEN 0 WHEN '전체 재번역' THEN 2 ELSE 1 END, tmdb_id", (model,))]
    log("남은 배우", len(left), "(Ctrl+C 로 멈춰도 다음에 이어서)")
    keep_awake()
    start, fails = time.time(), 0
    for i, pid in enumerate(left, 1):
        out = None
        for attempt in range(5):
            try:
                on, _, out, sec = translate(pid, model, ask, m, res)
                break
            except KeyboardInterrupt:
                raise
            except Exception as e:
                wait = 30 * (attempt + 1)
                log("오류 (배우 %d, %d번째): %s — %d초 뒤 다시" % (pid, attempt + 1, str(e)[:150], wait))
                time.sleep(wait)
                revive()
        else:
            log("배우 %d 건너뜀 (계속 오류)" % pid)
        fails += 0 if out else 1
        if i % 10 == 0 or i == len(left):
            per = (time.time() - start) / i
            log("%d / %d  실패 %d  평균 %.1f초  남은 시간 약 %.1f시간" % (i, len(left), fails, per,
                                                                 per * (len(left) - i) / 3600))
    open(os.path.join(HERE, "done.flag"), "w").write(time.strftime("%Y-%m-%d %H:%M"))
    log("전부 끝남")
    status()


def status():
    res = results()
    log("번역할 배우", res.execute("SELECT COUNT(*) FROM todo").fetchone()[0])
    for model, ok, bad, sec in res.execute("SELECT model, SUM(ok), SUM(1-ok), AVG(sec) FROM bio GROUP BY model"):
        log("  %s: 성공 %d, 실패 %d, 평균 %.1f초" % (model, ok, bad, sec))


def main():
    a = sys.argv[1:]
    if a[:1] == ["compare"] and len(a) > 1:
        compare(a[1:])
    elif a[:1] == ["run"] and len(a) in (2, 3) and a[2:] in ([], ["--all"]):
        run(a[1], a[2:] == ["--all"])
    elif a[:1] == ["status"]:
        status()
    else:
        print(__doc__)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("멈춤. 다시 실행하면 이어서 합니다.")

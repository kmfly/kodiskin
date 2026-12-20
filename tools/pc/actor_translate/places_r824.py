"""R824: 배우 출생지 한글 번역 (집 PC GPU).

입력: 게시된 배우 DB 의 place_of_birth (한글이 없는 것, 서로 다른 값 약 8,400개)
출력: places_r824.db  place(src PK, ko, ok, cnt)    게시 DB 는 건드리지 않음 (합치기는 클라우드에서)
끝나면 places_r824_done.flag. 중간에 끊겨도 다시 실행하면 이어서 한다.

형식: 큰 곳 → 작은 곳, 쉼표 없이 띄어쓰기.  "Pittsburgh, Pennsylvania, U.S." → "미국 펜실베이니아주 피츠버그"
모델: gemma3:12b (지시를 따르는 모델이라 순서·형식을 맞추기 쉬움). 이상하면 한 번 더, 그래도 이상하면 비움 (ko='').
많은 배우가 쓰는 출생지부터 번역한다.

    python places_r824.py          실행
    python places_r824.py status   진행 상황
"""
import os, re, sqlite3, sys, threading, time
from concurrent.futures import ThreadPoolExecutor

import bulk as B
import retrans_r821 as R

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "places_r824.db")
DONE = os.path.join(HERE, "places_r824_done.flag")
MODEL = os.environ.get("PLACE_MODEL", "gemma3:12b")
WORKERS = int(os.environ.get("PLACE_WORKERS", "4"))

PROMPT = """Translate the birthplace below into Korean as used in Korean encyclopedias.
Rules:
- Order from the largest region to the smallest (country first), separated by single spaces, no commas.
- Use standard Korean spellings (국립국어원 외래어 표기). US states end with 주 (캘리포니아주), Korean/Japanese places keep their usual Korean names.
- Keep notes like "now Poland" as (현 폴란드).
- Output only the Korean place name, nothing else.

Examples:
Pittsburgh, Pennsylvania, U.S. -> 미국 펜실베이니아주 피츠버그
Nuneaton, Warwickshire, England, UK -> 영국 잉글랜드 워릭셔 너니턴
Toronto, Ontario, Canada -> 캐나다 온타리오주 토론토
Seoul, South Korea -> 대한민국 서울
Tokyo, Japan -> 일본 도쿄
Łódź, Rosja (obecnie Polska) -> 러시아 우치 (현 폴란드)
South Korean -> 대한민국

Birthplace: """


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def db():
    d = sqlite3.connect(OUT, check_same_thread=False)
    d.execute("CREATE TABLE IF NOT EXISTS place(src TEXT PRIMARY KEY, ko TEXT, ok INTEGER, cnt INTEGER)")
    return d


def good(src, ko):
    ko = (ko or "").strip().splitlines()[0].strip() if (ko or "").strip() else ""
    ko = re.sub(r"^(birthplace|출생지)\s*[:：]\s*", "", ko, flags=re.I)
    ko = ko.split("->")[-1].strip().strip('"\'“”‘’「」').rstrip(".。").strip()
    ko = re.sub(r"\s*,\s*", " ", ko)
    ko = re.sub(r"\s{2,}", " ", ko)
    if not ko or not re.search("[가-힣]", ko):
        return None
    if len(re.findall("[A-Za-z]", ko)) > 3:          # 영어가 남음
        return None
    if re.search(r"[\u3040-\u30ff\u0400-\u04ff\u0600-\u06ff]", ko):   # 가나·키릴·아랍 문자가 남음
        return None
    if len(ko) > max(24, len(src) * 1.6):
        return None
    return ko


def ask_fn():
    def ask(src, temperature):
        body = {"model": MODEL, "stream": False, "think": False,
                "messages": [{"role": "user", "content": PROMPT + src}],
                "options": {"temperature": temperature, "num_ctx": 1024, "num_predict": 60}}
        out = B.http(B.OLLAMA + "/api/chat", body, timeout=600)["message"]["content"]
        return re.sub(r"<think>.*?</think>", "", out, flags=re.S).strip()
    return ask


def status():
    d = db()
    print("출생지:", d.execute("SELECT COUNT(*), SUM(ok=1), SUM(ok=0), SUM(CASE WHEN ok=1 THEN cnt END) FROM place").fetchone(),
          "(전체, 성공, 실패, 성공한 배우 수)")
    print("끝 표시:", os.path.exists(DONE))


def run():
    m = sqlite3.connect("file:%s?mode=ro" % R.master(), uri=True)
    rows = m.execute("SELECT place_of_birth, COUNT(*) FROM actors WHERE TRIM(COALESCE(place_of_birth,''))<>'' "
                     "AND place_of_birth NOT GLOB '*[가-힣]*' GROUP BY place_of_birth ORDER BY 2 DESC").fetchall()
    d = db()
    have = {r[0] for r in d.execute("SELECT src FROM place")}
    todo = [r for r in rows if r[0] not in have]
    log("출생지 %d개, 남은 %d개" % (len(rows), len(todo)))
    if todo:
        B.gpu()
        B.keep_awake()
        B.ensure(MODEL)
        ask = ask_fn()
        lock = threading.Lock()
        t0 = time.time()
        n = [0]

        def one(row):
            src, cnt = row
            ko = None
            for temp in (0.0, 0.3):
                try:
                    ko = good(src, ask(src.strip(), temp))
                except Exception:
                    B.revive()
                    ko = None
                if ko:
                    break
            with lock:
                d.execute("INSERT OR REPLACE INTO place VALUES(?,?,?,?)", (src, ko or "", 1 if ko else 0, cnt))
                n[0] += 1
                if n[0] % 200 == 0 or n[0] == len(todo):
                    d.commit()
                    el = time.time() - t0
                    log("  %d / %d  (%.2f초/개, 남은 약 %.0f분)  예: %s → %s" % (
                        n[0], len(todo), el / n[0], el / n[0] * (len(todo) - n[0]) / 60, src, ko or "(실패)"))

        with ThreadPoolExecutor(WORKERS) as ex:
            list(ex.map(one, todo))
        d.commit()
    open(DONE, "w").close()
    log("끝")
    status()


if __name__ == "__main__":
    status() if sys.argv[1:2] == ["status"] else run()

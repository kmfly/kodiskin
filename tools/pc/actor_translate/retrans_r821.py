"""R821: 배우 소개 다시 번역 (집 PC GPU).

대상 (게시된 배우 DB 기준):
  - biography_source='deferred'                 번역에 실패해 소개가 비어 있는 배우
  - biography_source='tmdb_en_translategemma'   예전 작은 모델로 번역한 소개
TMDB 영어 소개와 출연작 한국어 제목을 다시 받아 translategemma:12b 로 번역하고, 결과는 retrans_r821.db 에만 쓴다
(게시 DB 는 건드리지 않음 — 합치기·게시는 클라우드에서). 중간에 끊겨도 다시 실행하면 이어서 한다.
끝나면 retrans_r821_done.flag 를 만든다.

    python retrans_r821.py          실행
    python retrans_r821.py status   진행 상황
"""
import json, os, sqlite3, sys, time, urllib.request

import bulk as B
import translator as T

HERE = os.path.dirname(os.path.abspath(__file__))
MASTER = os.path.join(HERE, "retrans_master.db")
OUT = os.path.join(HERE, "retrans_r821.db")
DONE = os.path.join(HERE, "retrans_r821_done.flag")
MODEL = "translategemma:12b"
SOURCES = ("deferred", "tmdb_en_translategemma")


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def master():
    man = json.loads(urllib.request.urlopen(B.MANIFEST, timeout=60).read())["actor"]
    if os.path.isfile(MASTER) and B_sha(MASTER) == man["sha256"]:
        return MASTER
    log("게시된 배우 DB 받기", man["size"] // 1048576, "MB")
    urllib.request.urlretrieve(man["url"], MASTER + ".tmp")
    if B_sha(MASTER + ".tmp") != man["sha256"]:
        raise SystemExit("받은 배우 DB sha 가 다릅니다")
    os.replace(MASTER + ".tmp", MASTER)
    return MASTER


def B_sha(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def out_db():
    d = sqlite3.connect(OUT)
    d.execute("CREATE TABLE IF NOT EXISTS bio(tmdb_id INTEGER PRIMARY KEY, src TEXT, en TEXT, ko TEXT, ok INTEGER, "
              "sec REAL, at TEXT)")
    return d


def status():
    d = out_db()
    print("번역 끝:", d.execute("SELECT COUNT(*), SUM(ok=1), SUM(ok=0), SUM(en='') FROM bio").fetchone(),
          "(전체, 성공, 실패, TMDB 영어 소개 없음)")
    print("끝 표시:", os.path.exists(DONE))


def run():
    B.gpu()
    m = sqlite3.connect("file:%s?mode=ro" % master(), uri=True)
    rows = m.execute("SELECT tmdb_id, original_name, korean_name, biography_source FROM actors WHERE biography_source IN (%s)"
                     % ",".join("?" * len(SOURCES)), SOURCES).fetchall()
    d = out_db()
    done = {r[0] for r in d.execute("SELECT tmdb_id FROM bio WHERE ok=1 OR en=''")}
    todo = [r for r in rows if r[0] not in done]
    log("대상 %d명, 남은 %d명" % (len(rows), len(todo)))
    if not todo:
        open(DONE, "w").close()
        status()
        return
    if not B.KEY:
        f = os.path.join(HERE, "tmdb_key.txt")
        B.KEY.append(os.environ.get("TMDB_API_KEY") or (open(f, encoding="utf-8-sig").read().strip() if os.path.isfile(f) else ""))
    B.keep_awake()
    B.ensure(MODEL)
    ask = B.asker(MODEL)
    t0 = time.time()
    for i, (pid, on, ko, src) in enumerate(todo, 1):
        p = B.tmdb_get("/person/%d" % pid, "en-US")
        if p is None:
            log("  TMDB 응답 없음", pid)
            continue
        en = str(p.get("biography") or "")
        terms = B.credit_terms(pid) or {}
        out, sec = "", 0.0
        if T.clean(en):
            t = time.time()
            for attempt in range(2):
                try:
                    out = T.translate_bio(en, ask, on or "", ko or "", terms)
                    break
                except Exception as exc:
                    log("  번역 오류, 모델 다시 띄움", pid, exc)
                    B.revive()
            sec = time.time() - t
        d.execute("INSERT OR REPLACE INTO bio VALUES(?,?,?,?,?,?,datetime('now'))",
                  (pid, src, en, out or "", 1 if out else 0, sec))
        d.commit()
        if i % 10 == 0 or i == len(todo):
            el = time.time() - t0
            log("  %d / %d  (%.1f초/명, 남은 약 %.0f분)" % (i, len(todo), el / i, el / i * (len(todo) - i) / 60))
    open(DONE, "w").close()
    log("끝")
    status()


if __name__ == "__main__":
    status() if sys.argv[1:2] == ["status"] else run()

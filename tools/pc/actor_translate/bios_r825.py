"""R825: 소개가 없는 배우(biography_source='none', 약 17,400명) 다시 찾아 번역 (집 PC GPU).

1단계 (TMDB, GPU 안 씀): 배우마다 /person/{id}/translations 를 받아 지금 있는 소개를 고른다.
   한국어 소개가 생겼으면 그대로 → 영어 → 그 밖의 언어 중 가장 긴 것 (일본어·중국어·스페인어 등)
2단계 (GPU): 고른 소개를 translategemma:12b 로 한국어 번역. 출연작이 많은 배우부터.
결과는 bios_r825.db 에만 쓴다 (게시 DB 는 건드리지 않음 — 합치기·게시는 클라우드에서).
끝나면 bios_r825_done.flag. 중간에 끊겨도 다시 실행하면 이어서 한다.

  src(tmdb_id PK, lang, text, terms, at)          1단계 결과 (lang='' 이면 어느 언어로도 소개 없음)
  bio(tmdb_id PK, lang, ko, ok, source, sec, at)  2단계 결과, source 는 배우 DB 의 biography_source 값

    python bios_r825.py          실행
    python bios_r825.py status   진행 상황
"""
import json, os, re, sqlite3, sys, threading, time
from concurrent.futures import ThreadPoolExecutor

import bulk as B
import retrans_r821 as R
import translator as T

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "bios_r825.db")
DONE = os.path.join(HERE, "bios_r825_done.flag")
MODEL = "translategemma:12b"
WORKERS = int(os.environ.get("BIO_WORKERS", "2"))
MIN_LEN = 40          # 이보다 짧은 소개는 쓰지 않음

# translategemma 가 다루는 언어 중 TMDB 에 자주 나오는 것
LANGS = {"en": "English", "ja": "Japanese", "zh": "Chinese", "es": "Spanish", "fr": "French", "de": "German",
         "it": "Italian", "pt": "Portuguese", "ru": "Russian", "pl": "Polish", "nl": "Dutch", "tr": "Turkish",
         "sv": "Swedish", "da": "Danish", "no": "Norwegian", "nb": "Norwegian", "fi": "Finnish", "cs": "Czech",
         "sk": "Slovak", "hu": "Hungarian", "ro": "Romanian", "bg": "Bulgarian", "el": "Greek", "uk": "Ukrainian",
         "hr": "Croatian", "sr": "Serbian", "sl": "Slovenian", "lt": "Lithuanian", "lv": "Latvian", "et": "Estonian",
         "th": "Thai", "vi": "Vietnamese", "id": "Indonesian", "ms": "Malay", "tl": "Filipino", "hi": "Hindi",
         "bn": "Bengali", "ta": "Tamil", "te": "Telugu", "ar": "Arabic", "he": "Hebrew", "fa": "Persian",
         "ca": "Catalan", "eu": "Basque", "gl": "Galician"}
CJK = ("ja", "zh")
OTHER_SCRIPT = re.compile(r"[^\s0-9A-Za-z가-힣ㄱ-ㅎㅏ-ㅣ\u00c0-\u024f.,;:!?'\"“”‘’()\[\]{}<>/\\\-–—_·…%&+=*#@~`^|$€£¥°§•]")
SENT = re.compile(r"(?<=[.!?。！？])\s*")


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def db():
    d = sqlite3.connect(OUT, check_same_thread=False)
    d.executescript("""
        CREATE TABLE IF NOT EXISTS src(tmdb_id INTEGER PRIMARY KEY, lang TEXT, text TEXT, terms TEXT, at TEXT);
        CREATE TABLE IF NOT EXISTS bio(tmdb_id INTEGER PRIMARY KEY, lang TEXT, ko TEXT, ok INTEGER, source TEXT,
                                       sec REAL, at TEXT);""")
    return d


def key():
    if not B.KEY:
        f = os.path.join(HERE, "tmdb_key.txt")
        B.KEY.append(os.environ.get("TMDB_API_KEY") or (open(f, encoding="utf-8-sig").read().strip() if os.path.isfile(f) else ""))
    if not B.KEY[0]:
        raise SystemExit("TMDB 키가 없습니다 (tmdb_key.txt)")


# ------------------------------------------------------------------ 1단계
def pick(tr):
    """translations 응답 → (lang, iso 지역 포함 언어, 소개). 없으면 ('', '', '')."""
    best = {}
    for t in (tr or {}).get("translations", []):
        lang = str(t.get("iso_639_1") or "")
        bio = str((t.get("data") or {}).get("biography") or "").strip()
        if lang == "ko" and len(re.findall("[가-힣]", bio)) < 20:
            continue
        if len(bio) < MIN_LEN or (lang != "ko" and lang not in LANGS):
            continue
        if lang not in best or len(bio) > len(best[lang][1]):
            best[lang] = ("%s-%s" % (lang, t.get("iso_3166_1") or ""), bio)
    for lang in ("ko", "en"):
        if lang in best:
            return lang, best[lang][0], best[lang][1]
    if not best:
        return "", "", ""
    lang = max(best, key=lambda l: len(best[l][1]) * (2 if l in CJK else 1))   # CJK 는 글자가 적어도 내용이 많다
    return lang, best[lang][0], best[lang][1]


def credit_terms(pid, lang_full):
    """출연작 제목(그 언어) → TMDB 한국어 제목."""
    a, k = B.tmdb_get("/person/%d/combined_credits" % pid, lang_full), B.tmdb_get("/person/%d/combined_credits" % pid, "ko-KR")
    if a is None or k is None:
        return None
    kot = {(c.get("media_type"), c.get("id")): c.get("title") or c.get("name") or ""
           for c in k.get("cast", []) + k.get("crew", [])}
    out = {}
    for c in a.get("cast", []) + a.get("crew", []):
        e = (c.get("title") or c.get("name") or "").strip()
        ko = kot.get((c.get("media_type"), c.get("id")), "").strip()
        if len(e) >= (2 if lang_full[:2] in CJK else 4) and ko and ko != e and re.search("[가-힣]", ko):
            out[e] = ko
    return out


def step_src(d, ids):
    have = {r[0] for r in d.execute("SELECT tmdb_id FROM src")}
    need = [i for i in ids if i not in have]
    log("1단계 TMDB 소개 찾기: %d명 중 남은 %d명" % (len(ids), len(need)))
    if not need:
        return

    def one(pid):
        tr = B.tmdb_get("/person/%d/translations" % pid, "en-US")
        if tr is None:
            return pid, None
        lang, full, text = pick(tr)
        terms = {}
        if lang and lang != "ko":
            terms = credit_terms(pid, full if len(full) == 5 else lang)
            if terms is None:
                return pid, None
        return pid, (lang, text, json.dumps(terms, ensure_ascii=False))

    found = 0
    with ThreadPoolExecutor(8) as ex:
        for i, (pid, r) in enumerate(ex.map(one, need), 1):
            if r is not None:
                d.execute("INSERT OR REPLACE INTO src VALUES(?,?,?,?,datetime('now'))", (pid,) + r)
                found += 1 if r[0] else 0
            if i % 500 == 0 or i == len(need):
                d.commit()
                log("  %d / %d  (소개 찾음 %d)" % (i, len(need), found))
    d.commit()


# ------------------------------------------------------------------ 2단계
def prompt(lang):
    name = LANGS.get(lang, "English")
    return ("You are a professional %s (%s) to Korean (ko) translator. Your goal is to accurately convey "
            "the meaning and nuances of the original %s text while adhering to Korean grammar, vocabulary, "
            "and cultural sensitivities.\nProduce only the Korean translation, without any additional "
            "explanations or commentary. Please translate the following %s text into Korean:\n\n\n") % (name, lang, name, name)


def asker(lang):
    head = prompt(lang)

    def ask(text, temperature):
        body = {"model": MODEL, "stream": False, "think": False,
                "messages": [{"role": "user", "content": head + text}],
                "options": {"temperature": temperature, "num_ctx": 4096, "num_predict": 2000}}
        return B.http(B.OLLAMA + "/api/chat", body, timeout=1800)["message"]["content"].strip()
    return ask


def problem(src, ko):
    p = T.problem(src, ko)
    if p:
        return p
    ko = str(ko or "")
    other = len(OTHER_SCRIPT.findall(ko))
    if other > max(3, 0.05 * len(ko)):
        return "원문 글자 남음"
    return ""


def chunks(paragraph, size):
    out = []
    for s in [x for x in SENT.split(paragraph) if x.strip()]:
        if out and len(out[-1]) + len(s) < size:
            out[-1] += (" " if not re.search(r"[。！？]$", out[-1]) else "") + s
        else:
            out.append(s)
    return out


def piece(text, ask):
    for temperature in (0, 0.3, 0.6):
        ko = ask(text, temperature)
        if not problem(text, ko):
            return ko
    parts = [x for x in SENT.split(text) if x.strip()]
    if len(parts) < 2:
        return None
    done = [piece(p, ask) for p in parts]
    return None if None in done else " ".join(done)


def translate_other(text, lang, ask, names, terms):
    text = T.clean(text)
    if not text:
        return ""
    for src, ko in names:
        if src and ko and re.search("[가-힣]", ko) and len(src) >= 2:
            text = text.replace(src, ko)
    text = T.apply_terms(text, terms)
    size = 300 if lang in CJK else 700
    paras = []
    for para in re.split(r"\n\s*\n", text):
        done = [piece(c, ask) for c in chunks(para.replace("\n", " "), size)]
        if None in done:
            return None
        paras.append(" ".join(done))
    return "\n\n".join(paras)


def step_bio(d, m):
    info = {r[0]: r[1:] for r in m.execute(
        "SELECT tmdb_id, original_name, source_name, korean_name, COALESCE(source_work_count,0) FROM actors "
        "WHERE biography_source='none'")}
    done = {r[0] for r in d.execute("SELECT tmdb_id FROM bio WHERE ok=1")}
    rows = [r for r in d.execute("SELECT tmdb_id, lang, text, terms FROM src WHERE lang<>''") if r[0] not in done and r[0] in info]
    rows.sort(key=lambda r: -info[r[0]][3])
    # 한국어 소개는 번역 없이 바로
    for pid, lang, text, _t in [r for r in rows if r[1] == "ko"]:
        d.execute("INSERT OR REPLACE INTO bio VALUES(?,?,?,?,?,?,datetime('now'))",
                  (pid, "ko", T.clean(text), 1, "tmdb_ko", 0.0))
    d.commit()
    rows = [r for r in rows if r[1] != "ko"]
    by = {}
    for r in rows:
        by[r[1]] = by.get(r[1], 0) + 1
    log("2단계 번역: %d명  언어별 %s" % (len(rows), ", ".join("%s %d" % kv for kv in sorted(by.items(), key=lambda kv: -kv[1]))))
    if not rows:
        return
    B.keep_awake()
    B.ensure(MODEL)
    asks = {}
    lock = threading.Lock()
    t0 = time.time()
    n = [0]

    def one(r):
        pid, lang, text, terms = r
        on, sn, ko_name, _w = info[pid]
        ask = asks.setdefault(lang, asker(lang))
        t = time.time()
        out = None
        for attempt in range(2):
            try:
                if lang == "en":
                    out = T.translate_bio(text, ask, on or sn or "", ko_name or "", json.loads(terms or "{}"))
                else:
                    out = translate_other(text, lang, ask, [(on, ko_name), (sn, ko_name)], json.loads(terms or "{}"))
                break
            except Exception as exc:
                log("  번역 오류, 모델 다시 띄움", pid, exc)
                B.revive()
        source = "tmdb_%s_translategemma12b" % lang
        with lock:
            d.execute("INSERT OR REPLACE INTO bio VALUES(?,?,?,?,?,?,datetime('now'))",
                      (pid, lang, out or "", 1 if out else 0, source, time.time() - t))
            d.commit()
            n[0] += 1
            if n[0] % 20 == 0 or n[0] == len(rows):
                el = time.time() - t0
                log("  %d / %d  (%.1f초/명, 남은 약 %.0f분)" % (n[0], len(rows), el / n[0], el / n[0] * (len(rows) - n[0]) / 60))

    with ThreadPoolExecutor(WORKERS) as ex:
        list(ex.map(one, rows))


def status():
    d = db()
    print("1단계:", d.execute("SELECT COUNT(*), SUM(lang<>''), SUM(lang='ko'), SUM(lang='en'), SUM(lang NOT IN ('','ko','en')) FROM src").fetchone(),
          "(확인, 소개 있음, 한국어, 영어, 다른 언어)")
    print("2단계:", d.execute("SELECT COUNT(*), SUM(ok=1), SUM(ok=0) FROM bio").fetchone(), "(전체, 성공, 실패)")
    print("끝 표시:", os.path.exists(DONE))


def run():
    key()
    B.gpu()
    m = sqlite3.connect("file:%s?mode=ro" % R.master(), uri=True)
    ids = [r[0] for r in m.execute("SELECT tmdb_id FROM actors WHERE biography_source='none' "
                                   "ORDER BY COALESCE(source_work_count,0) DESC")]
    d = db()
    step_src(d, ids)
    step_bio(d, m)
    open(DONE, "w").close()
    log("끝")
    status()


if __name__ == "__main__":
    status() if sys.argv[1:2] == ["status"] else run()

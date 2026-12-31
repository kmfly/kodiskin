#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R812: 오라클 서버에서 PKM 배우 DB 를 매일 갱신한다 (집 NAS 판을 대신함).

오라클 Plex 는 SJVA 에이전트라 작품에 TMDB 번호가 없다. 그래서 집 PC 일괄 작업(R811)과 같은 방법을 쓴다:
배우 사진 파일 이름 = TMDB 사진, 사진이 없으면 같은 이름 후보 중 Plex 작품에 나온 사람이 딱 한 명일 때만.

    python3 pkm_actor.py collect          Plex 에서 DB 에 없는 배우 → TMDB 찾기·정보·위키데이터 (Plex 켜진 상태)
    python3 pkm_actor.py need-translate   번역할 이름·소개가 있으면 0, 없으면 1 (run.sh 가 씀)
    python3 pkm_actor.py translate        이름(gemma3:12b + translategemma 두 번째 의견) · 소개(translategemma:12b)
    python3 pkm_actor.py translate-gemini 위 번역을 Gemini 무료 모델로 (Plex 를 멈추지 않음). 못 한 것은 다음 날
    python3 pkm_actor.py merge            끝난 배우를 마스터 DB 에 넣음
    python3 pkm_actor.py publish-if-due   바뀐 게 있고 PUBLISH_DAYS 가 지났으면 게시 (PUBLISH=1 일 때만)
    python3 pkm_actor.py status

값은 .env (run.sh 가 읽음): TMDB_API_KEY, GITHUB_TOKEN, PUBLISH, PUBLISH_DAYS, NAME_LIMIT, BIO_LIMIT,
TRANSLATOR(gemini 또는 local), GEMINI_API_KEY.
Plex 토큰은 같은 서버의 Plex 설정 파일(Preferences.xml)에서 읽는다 (PLEX_TOKEN 이 있으면 그것을 씀).
"""
import base64, datetime, glob, hashlib, json, os, re, shutil, sqlite3, subprocess, sys, time
import unicodedata, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.normpath(os.path.join(HERE, "..", "..", "pc", "actor_translate"))
DATA = os.environ.get("DATA_DIR", "/opt/pkm-actor/data")
os.makedirs(DATA, exist_ok=True)
sys.path.insert(0, SRC)
import bulk as B          # noqa: E402
import translator as T    # noqa: E402
import newactors as N     # noqa: E402

B.HERE = DATA
B.MASTER = os.path.join(DATA, "actor_ko_master.db")
N.HERE = DATA
N.INPUT = os.path.join(DATA, "empty_input.json")
N.OUT = os.path.join(DATA, "work.db")
MASTER = B.MASTER
DIST = os.path.join(DATA, "dist", "actor_ko_master.db")
CODE_REPO, ASSET_REPO, BRANCH = "kmfly/kodiskin", "kmfly/PKM-Ratings", "actor-db"
MANIFEST_PATH = "Plexkm.KM/actor/manifest.json"
LATE_DAYS = 2.5             # 새벽마다 한 번 도니 세 번째 실패한 밤에 표시된다
PLEX_URL = os.environ.get("PLEX_URL", "http://127.0.0.1:32400").rstrip("/")
TG = "translategemma:12b"
log = B.log


def compact(s):
    return re.sub(r"[\W_]+", "", str(s or "").lower())


def aln(s):
    return re.sub(r"\s+", " ", str(s or "").strip().lower())


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def work():
    if not os.path.isfile(N.INPUT):
        open(N.INPUT, "w").write("[]")
    d = N.db()
    d.executescript("""
        CREATE TABLE IF NOT EXISTS names2(tmdb_id INTEGER PRIMARY KEY, first TEXT, tg TEXT, pick TEXT, how TEXT);
        CREATE TABLE IF NOT EXISTS items(rk TEXT PRIMARY KEY, updated TEXT);
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);""")
    return d


def meta(d, k, v=None):
    if v is None:
        r = d.execute("SELECT value FROM meta WHERE key=?", (k,)).fetchone()
        return r[0] if r else ""
    d.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, str(v)))
    d.commit()


# ------------------------------------------------------------------ 마스터 DB
def gh(path, method="GET", data=None, raw=False, host="https://api.github.com", timeout=120):
    h = {"User-Agent": B.UA, "Accept": "application/vnd.github.raw" if raw else "application/vnd.github+json"}
    tok = os.environ.get("GITHUB_TOKEN", "")
    if tok:
        h["Authorization"] = "Bearer " + tok
    body = json.dumps(data).encode() if data is not None else None
    if body:
        h["Content-Type"] = "application/json"
    with urllib.request.urlopen(urllib.request.Request(host + path, body, h, method=method), timeout=timeout) as r:
        out = r.read()
    return out if raw else json.loads(out or b"{}")


def remote_manifest():
    """raw.githubusercontent 는 몇 분 캐시되므로 API 로 읽는다."""
    return json.loads(gh("/repos/%s/contents/%s" % (CODE_REPO, MANIFEST_PATH), raw=True))


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def sync_master(d):
    """게시본이 바뀌었으면 새로 받는다. 받은 뒤 이미 끝난 배우는 merge 가 다시 넣는다 (멱등)."""
    man = remote_manifest()["actor"]
    if meta(d, "base_sha") == man["sha256"] and os.path.isfile(MASTER):
        return man
    log("게시본 배우 DB 받기 (%d명)" % man["actors"])
    body = B.http(man["url"], timeout=1800)
    if hashlib.sha256(body).hexdigest() != man["sha256"]:
        raise SystemExit("내려받은 DB 가 manifest 와 다릅니다")
    tmp = MASTER + ".tmp"
    open(tmp, "wb").write(body)
    os.replace(tmp, MASTER)
    meta(d, "base_sha", man["sha256"])
    meta(d, "local_added", 0)
    return man


# ------------------------------------------------------------------ 1. 수집 (Plex)
def plex_token():
    t = os.environ.get("PLEX_TOKEN", "")
    if t:
        return t
    for p in glob.glob("/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/Preferences.xml"):
        m = re.search(r'PlexOnlineToken="([^"]+)"', open(p, encoding="utf-8", errors="ignore").read())
        if m:
            return m.group(1)
    raise SystemExit("Plex 토큰을 찾지 못했습니다 (.env 에 PLEX_TOKEN)")


def plex(path, **params):
    url = PLEX_URL + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"X-Plex-Token": plex_token(), "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read()).get("MediaContainer", {})


PLEX_DB = os.environ.get("PLEX_DB", "/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/"
                                    "Plug-in Support/Databases/com.plexapp.plugins.library.db")


def collect(d):
    """Plex 의 DB 를 읽기 전용으로 읽는다. API(/library/metadata)는 부를 때마다 영상 파일을 즉석 분석해서
    (rclone 구글 드라이브) 느리고 부담이 크다. DB 는 7초 정도에 전체 출연진을 준다."""
    m = sqlite3.connect(MASTER)
    known = {r[0] for r in m.execute("SELECT source_name_normalized FROM actors")}
    known |= {r[0] for r in m.execute("SELECT alias_compact FROM actor_alias")}
    known |= {compact(r[0]) for r in d.execute("SELECT name FROM want")}
    skip = re.compile(os.environ.get("SKIP_SECTIONS", r"JAV|성인|adult|19\+"), re.I)   # 성인물 라이브러리는 넣지 않는다
    p = sqlite3.connect("file:%s?mode=ro" % PLEX_DB, uri=True, timeout=60)
    secs = [(i, n) for i, n in p.execute("SELECT id, name FROM library_sections WHERE section_type IN (1, 2)")
            if not skip.search(n or "")]
    log("  라이브러리 %d개: %s" % (len(secs), ", ".join(n for _, n in secs)))
    # R812 (KM 12-20): 지금 있는 작품의 배우는 집 PC 일괄 작업(R811)이 맡았다. 오라클은 이 뒤로 새로 추가된
    # 작품의 배우만 한다.  처음 실행하면 기준 시각만 정하고 아무것도 넣지 않는다.
    newest = p.execute("SELECT MAX(added_at) FROM metadata_items WHERE metadata_type IN (1, 2)").fetchone()[0] or 0
    base = int(meta(d, "plex_added_after") or 0)
    if not base:
        meta(d, "plex_added_after", newest)
        log("1. 수집: 기준 시각을 정함 (%s). 이 뒤로 추가되는 작품만 본다" %
            time.strftime("%Y-%m-%d %H:%M", time.localtime(newest)))
        p.close()
        return
    q = ("SELECT mi.metadata_type, mi.title, mi.original_title, mi.year, t.tag, t.user_thumb_url "
         "FROM taggings tg JOIN tags t ON t.id = tg.tag_id JOIN metadata_items mi ON mi.id = tg.metadata_item_id "
         "WHERE t.tag_type = 6 AND mi.metadata_type IN (1, 2) AND mi.library_section_id IN (%s) AND mi.added_at > %d"
         % (",".join(str(i) for i, _ in secs), base))
    want, rows = {}, 0
    for mtype, title, orig, year, name, thumb in p.execute(q):
        rows += 1
        name = str(name or "").strip()
        if not re.search("[A-Za-z]{2}", name) or compact(name) in known:
            continue
        thumb = str(thumb or "")
        thumb = thumb.rsplit("/", 1)[-1] if "image.tmdb.org" in thumb else ""
        w = want.setdefault(name, {"count": 0, "thumb": "", "works": []})
        w["count"] += 1
        w["thumb"] = w["thumb"] or thumb
        if len(w["works"]) < 20:
            w["works"].append(["movie" if mtype == 1 else "tv", title or "", orig or "", int(year or 0), 1])
    p.close()
    meta(d, "plex_added_after", newest)
    d.executemany("INSERT OR IGNORE INTO want VALUES(?,?,?,?)",
                  [(n, w["count"], w["thumb"], json.dumps(w["works"], ensure_ascii=False)) for n, w in want.items()])
    d.commit()
    log("1. 수집: 새 작품의 출연 기록 %d, DB 에 없는 새 배우 이름 %d" % (rows, len(want)))


def cmd_collect():
    N.key()
    d = work()
    sync_master(d)
    collect(d)
    master_ids = {r[0] for r in sqlite3.connect(MASTER).execute("SELECT tmdb_id FROM actors")}
    N.step_find(d, master_ids)
    N.step_info(d)
    N.step_wiki(d)


# ------------------------------------------------------------------ 2. 번역 (Plex 멈춘 동안)
def pending(d):
    names = d.execute("SELECT COUNT(*) FROM person WHERE tmdb_id NOT IN (SELECT tmdb_id FROM names)").fetchone()[0]
    second = d.execute("SELECT COUNT(*) FROM names WHERE how LIKE 'model%' AND tmdb_id NOT IN "
                       "(SELECT tmdb_id FROM names2)").fetchone()[0]
    second += d.execute("SELECT COUNT(*) FROM names2 WHERE how='judge'").fetchone()[0]
    bios = 0
    for pid, data in d.execute("SELECT tmdb_id, data FROM person WHERE tmdb_id NOT IN (SELECT tmdb_id FROM bio)"):
        bios += 1 if T.clean(json.loads(data).get("biography") or "") else 0
    return names, second, bios


JUDGE_PROMPT = ("Two Korean Hangul transliterations of a foreign actor's name are given. Choose the one that follows "
                "the official Korean loanword orthography (외래어 표기법) for the person's language and the spelling "
                "Korean media commonly use. If both are wrong, write the correct one. Answer with the Korean name only, "
                "on one line.\n\nName: %s\nBirthplace: %s\nA: %s\nB: %s")


def _good(x):
    return bool(x) and re.fullmatch(r"[가-힣A-Z. \-·]+", x) is not None and re.search("[가-힣]", x) is not None


def _norm(s):
    return re.sub(r"[\s\-·・.,'‧]", "", s or "")


def _chat(model, content):
    body = {"model": model, "stream": False, "think": False, "messages": [{"role": "user", "content": content}],
            "options": {"temperature": 0, "num_ctx": 1024, "num_predict": 40}}
    out = B.http(B.OLLAMA + "/api/chat", body, timeout=900)["message"]["content"]
    out = re.sub(r"<think>.*?</think>", "", out, flags=re.S).strip().strip('"*').splitlines()
    return re.sub(r"^[AB][:.)]\s*", "", out[0].strip() if out else "").strip()


def second_tg(d):
    """R811b names2 와 같은 두 번째 의견, 1단계: translategemma 로 한 번 더 (모델을 번갈아 올리지 않게 나눔)."""
    rows = d.execute("SELECT n.tmdb_id, n.ko, p.data FROM names n JOIN person p ON p.tmdb_id=n.tmdb_id "
                     "WHERE n.how LIKE 'model%' AND n.tmdb_id NOT IN (SELECT tmdb_id FROM names2)").fetchall()
    lim = int(os.environ.get("NAME_LIMIT", "0") or 0)
    rows = rows[:lim] if lim else rows
    if not rows:
        return
    log("4b. 이름 두 번째 의견 (translategemma)", len(rows))
    B.ensure(TG)
    ask = B.asker(TG)
    for pid, ko, data in rows:
        on = json.loads(data).get("name") or ""

        def one():
            tg = (ask(on, 0) or "").strip().strip('"*').splitlines()
            return tg[0].strip() if tg else ""
        tg = B.safe(one, pid)
        if tg is None:
            continue
        how = "agree" if _good(ko) and _norm(tg) == _norm(ko) else ("keep" if not _good(tg) else "judge")
        d.execute("INSERT OR REPLACE INTO names2 VALUES(?,?,?,?,?)", (pid, ko, tg, ko, how))
        d.commit()


def second_judge(d):
    """2단계: 둘이 다르면 gemma3 가 외래어 표기법 기준으로 고른다."""
    rows = d.execute("SELECT x.tmdb_id, x.first, x.tg, p.data FROM names2 x JOIN person p ON p.tmdb_id=x.tmdb_id "
                     "WHERE x.how='judge'").fetchall()
    if not rows:
        return
    log("4c. 이름 고르기 (gemma3)", len(rows))
    B.ensure(B.NAME_MODEL)
    for pid, ko, tg, data in rows:
        p = json.loads(data)
        pick = B.safe(lambda: _chat(B.NAME_MODEL, JUDGE_PROMPT % (p.get("name") or "", p.get("place_of_birth") or "-",
                                                                  ko or "-", tg)), pid)
        if pick is None:
            continue
        if not _good(pick):
            how, pick = "keep", ko
        elif _norm(pick) == _norm(ko):
            how = "judge_first"
        else:
            how = "judge_tg" if _norm(pick) == _norm(tg) else "judge_new"
        d.execute("UPDATE names2 SET pick=?, how=? WHERE tmdb_id=?", (pick, how, pid))
        d.commit()


def cmd_translate():
    # 모델을 바꿔 올릴 때마다 몇 분씩 걸리므로 모델별로 묶는다: gemma3 → translategemma → gemma3
    d = work()
    N.step_names(d)          # gemma3:12b (근거가 없을 때만)
    second_tg(d)             # translategemma:12b
    N.step_bios(d)           # translategemma:12b
    second_judge(d)          # gemma3:12b


def bio_by(d):
    """bio 표에 누가 번역했는지 칸을 더한다 (게시본의 biography_source 에 적는다)."""
    if "by" not in {r[1] for r in d.execute("PRAGMA table_info(bio)")}:
        d.execute('ALTER TABLE bio ADD COLUMN "by" TEXT')
        d.commit()


def cmd_translate_gemini():
    """이름(근거 -> Gemini 세 번 물어 두 번 이상 같은 답) · 갈린 이름 고르기 · 소개."""
    import gemini as G
    d = work()
    bio_by(d)
    try:
        g = G.Gemini(log, int(os.environ.get("GEMINI_LIMIT") or 150), float(os.environ.get("GEMINI_MINUTES") or 40))
    except G.Stop as e:
        log("Gemini 를 쓸 수 없음:", e)
        return 1
    # 이름: 근거가 있으면 그것
    left = N.names_by_evidence(d)
    left += [(pid, json.loads(data)) for pid, data in d.execute(      # 전에 한글 이름을 얻지 못한 사람
        "SELECT n.tmdb_id, p.data FROM names n JOIN person p ON p.tmdb_id=n.tmdb_id WHERE n.ko=''")]
    judge = d.execute("SELECT x.tmdb_id, x.first, x.tg, p.data FROM names2 x JOIN person p ON p.tmdb_id=x.tmdb_id "
                      "WHERE x.how='judge'").fetchall()

    def who(pid, p, *cands):
        other = [a for a in (p.get("also_known_as") or []) if not re.search("[가-힣]", a)]
        c = sorted({G.tidy(x) for x in cands if G.good_name(G.tidy(x))})
        return dict({"id": pid, "name": p.get("name") or "", "birthplace": p.get("place_of_birth") or "", "other": other[:4]},
                    **({"candidates": c} if c else {}))
    people = [who(pid, p) for pid, p in left] + [who(pid, json.loads(data), a, b) for pid, a, b, data in judge]
    if people:
        log("4. 이름: Gemini 에게 새 이름 %d, 갈린 이름 %d" % (len(left), len(judge)))
        got = G.names(g, people)
        for pid, p in left:
            if pid in got:
                d.execute("INSERT OR REPLACE INTO names VALUES(?,?,?)", (pid, got[pid][0], "gemini%d" % got[pid][1]))
                d.execute("UPDATE names2 SET pick=?, how='gemini' WHERE tmdb_id=?", (got[pid][0], pid))
        for pid, first, tg, _data in judge:
            if pid in got:
                pick = got[pid][0]
                how = "judge_first" if G.norm(pick) == G.norm(first) else "judge_tg" if G.norm(pick) == G.norm(tg) else "judge_new"
                d.execute("UPDATE names2 SET pick=?, how=? WHERE tmdb_id=?", (first if how == "judge_first" else pick, how, pid))
        d.commit()
        log("  정해짐 %d, 답이 갈려 다음에 다시 %d" % (len(got), len(people) - len(got)))
    # 소개: 처음인 사람 먼저, 전에 실패한 사람은 맨 뒤 (실패한 사람이 매일 앞을 막지 않게)
    names = dict(d.execute("SELECT tmdb_id, ko FROM names"))
    names.update(d.execute("SELECT tmdb_id, pick FROM names2 WHERE how IN ('judge_tg','judge_new')").fetchall())
    rows = []
    for pid, data, terms, at in d.execute("SELECT p.tmdb_id, p.data, p.terms, b.at FROM person p LEFT JOIN bio b ON b.tmdb_id=p.tmdb_id "
                                          "WHERE b.tmdb_id IS NULL OR b.ok<>1 ORDER BY b.at IS NOT NULL, b.at, p.tmdb_id"):
        p = json.loads(data)
        if pid in names and T.clean(p.get("biography") or ""):
            rows.append((pid, p, names[pid], json.loads(terms or "{}")))
    rows = rows[:int(os.environ.get("GEMINI_BIOS") or 300)]
    n = {0: 0, 1: 0}
    if rows:
        log("5. 소개: Gemini 에게 %d" % len(rows))
        w = sqlite3.connect(N.OUT, timeout=60, check_same_thread=False)

        def save(pid, ko, ok, sec):
            n[ok] += 1
            w.execute("INSERT OR REPLACE INTO bio(tmdb_id,ko,ok,sec,at,\"by\") VALUES(?,?,?,?,datetime('now'),'gemini')", (pid, ko, ok, sec))
            w.commit()
        G.bios(g, rows, save)
        w.close()
        log("  됨 %d, 못 씀 %d, 못 물음 %d" % (n[1], n[0], len(rows) - n[0] - n[1]))
    log("Gemini %d번 씀%s" % (g.sent, ". 멈춘 까닭: " + g.why if g.why else ""))
    if g.got:
        meta(d, "translate_ok", int(time.time()))
    return 0


# ------------------------------------------------------------------ 3. 마스터에 넣기 (R811 규칙)
FIX = {"Danny Bowien": "대니 보위엔", "ChoiIl-soon": "최일순", "David Ganly": "데이비드 갠리"}


def merge_into(m, d):
    """끝난 배우(이름이 정해진 사람)를 넣는다. 소개는 성공하면 넣고, 아직이면 deferred 로 두었다가 나중에 채운다."""
    have = {r[0]: r[1] for r in m.execute("SELECT tmdb_id, match_method FROM actors")}
    want = {r[0]: r[1] for r in d.execute("SELECT name, count FROM want")}
    names = {r[0]: r[1] for r in d.execute("SELECT tmdb_id, ko FROM names")}
    pick = {}
    for tid_, p_ in d.execute("SELECT tmdb_id, pick FROM names2 WHERE how IN ('judge_tg','judge_new')"):
        p_ = re.sub(r"[\s.。,\"'“”‘’`]+$", "", re.sub(r"^[\s\"'“”‘’`]+", "", str(p_ or "")))
        if p_ and re.fullmatch(r"[가-힣]+(?: [가-힣]+)*", p_):   # 한글 이름만 (설명·영문 섞이면 버림)
            pick[tid_] = p_
    bio_by(d)
    bios, by = {}, {}
    for tid_, ko_, ok_, by_ in d.execute('SELECT tmdb_id, ko, ok, "by" FROM bio'):
        bios[tid_], by[tid_] = (ko_, ok_), "tmdb_en_gemini" if by_ == "gemini" else "tmdb_en_translategemma12b"
    wiki = {r[0]: (r[1], r[2]) for r in d.execute("SELECT tmdb_id, label, kowiki FROM wiki")}
    stat = {"added": 0, "alias": 0, "bio_filled": 0}
    ts = now()

    def alias(tid, a, src):
        if a and str(a).strip():
            m.execute("INSERT OR IGNORE INTO actor_alias(tmdb_id,alias,alias_normalized,alias_compact,source) "
                      "VALUES(?,?,?,?,?)", (tid, str(a).strip(), aln(a), compact(a), src))

    for name, tid, method in d.execute("SELECT name, tmdb_id, method FROM found").fetchall():
        if not tid or method in ("none", "many", "error"):
            continue
        if tid in have:
            alias(tid, name, "plex_name_r811")
            if str(have[tid] or "").startswith("plex_"):
                # 두 번째 의견으로 이름이 바뀌었으면 (모델 이름 그대로일 때만) 고친다
                if (tid in pick and tid in names and pick[tid] != names[tid] and name not in FIX
                        and len(pick[tid].split()) >= len(str(names[tid] or "").split())):   # 이름 일부를 빼먹은 판정은 안 씀
                    n_ = m.execute("UPDATE actors SET korean_name=?, updated_at=? WHERE tmdb_id=? AND korean_name=?",
                                   (pick[tid], str(int(time.time())), tid, names[tid])).rowcount
                    if n_:
                        alias(tid, pick[tid], "korean_name_r812")
                        stat["name_fixed"] = stat.get("name_fixed", 0) + n_
                ko = pick.get(tid) or names.get(tid) or ""
                if re.search("[가-힣]", ko):           # 이름을 못 얻어 영어로 들어갔던 사람
                    n_ = m.execute("UPDATE actors SET korean_name=?, updated_at=? WHERE tmdb_id=? AND korean_name NOT GLOB '*[가-힣]*'",
                                   (ko, str(int(time.time())), tid)).rowcount
                    if n_:
                        alias(tid, ko, "korean_name_r812")
                        stat["name_fixed"] = stat.get("name_fixed", 0) + n_
                b, ok = bios.get(tid, (None, None))
                if ok == 1 and b:
                    stat["bio_filled"] += m.execute(
                        "UPDATE actors SET korean_biography=?, biography_source=?, updated_at=? "
                        "WHERE tmdb_id=? AND biography_source='deferred'", (b, by[tid], str(int(time.time())), tid)).rowcount
            stat["alias"] += 1
            continue
        if tid not in names:
            continue                       # 이름이 아직 안 정해짐 (다음 번역 때)
        row = d.execute("SELECT data FROM person WHERE tmdb_id=?", (tid,)).fetchone()
        if not row:
            continue
        p = json.loads(row[0])
        ko = FIX.get(name) or pick.get(tid) or names.get(tid) or ""
        ko = ko.strip() or (p.get("name") or name)
        b, ok = bios.get(tid, (None, None))
        if ok == 1 and b:
            bio, bsrc = b, by[tid]
        elif T.clean(p.get("biography") or ""):
            bio, bsrc = None, "deferred"
        else:
            bio, bsrc = None, "none"
        ext = p.get("external_ids") or {}
        lab, kow = wiki.get(tid, ("", ""))
        wk = kow or (lab if re.search("[가-힣]", lab or "") else "")
        m.execute("""INSERT INTO actors(source_name,source_name_normalized,korean_name,original_name,tmdb_id,birthday,
            deathday,place_of_birth,profile_path,also_known_as,known_for_department,gender,imdb_id,wikidata_id,
            korean_biography,biography_source,match_method,source_work_count,created_at,updated_at,
            country_of_citizenship_json,occupations_json,wikidata_ko_name) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (name, compact(name), ko, p.get("name") or name, tid, p.get("birthday"), p.get("deathday"),
                   p.get("place_of_birth"), p.get("profile_path"), json.dumps(p.get("also_known_as") or [], ensure_ascii=False),
                   p.get("known_for_department"), p.get("gender"), p.get("imdb_id") or ext.get("imdb_id"),
                   ext.get("wikidata_id"), bio, bsrc, "plex_%s_r811" % method, want.get(name, 1), ts,
                   str(int(time.time())), "[]", "[]", wk))
        have[tid] = "plex_%s_r811" % method
        stat["added"] += 1
        alias(tid, name, "source_name")
        alias(tid, p.get("name"), "original_name")
        alias(tid, ko, "korean_name")
        if wk:
            alias(tid, wk, "wikidata_ko_name")
        for a in (p.get("also_known_as") or [])[:30]:
            alias(tid, a, "also_known_as")
    return stat


def cmd_merge():
    d = work()
    sync_master(d)
    m = sqlite3.connect(MASTER)
    stat = merge_into(m, d)
    m.commit()
    m.close()
    n = stat["added"] + stat["bio_filled"] + stat.get("name_fixed", 0)
    if n:
        meta(d, "local_added", int(meta(d, "local_added") or 0) + n)
    log("3. 넣기", stat, "게시 전 누적 바뀜", meta(d, "local_added"))


# ------------------------------------------------------------------ 4. 게시
def build_dist():
    os.makedirs(os.path.dirname(DIST), exist_ok=True)
    shutil.copyfile(MASTER, DIST + ".tmp")
    c = sqlite3.connect(DIST + ".tmp")
    rows = c.execute("SELECT COUNT(*) FROM actors").fetchone()[0]
    for k, v in (("actor_rows", rows), ("unique_tmdb_ids", c.execute("SELECT COUNT(DISTINCT tmdb_id) FROM actors").fetchone()[0]),
                 ("alias_rows", c.execute("SELECT COUNT(*) FROM actor_alias").fetchone()[0]),
                 ("built_at_utc", now() + "+00:00"), ("built_by", "oracle R812")):
        c.execute("INSERT OR REPLACE INTO actor_master_meta(key,value) VALUES(?,?)", (k, str(v)))
    c.commit()
    if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise SystemExit("무결성 검사 실패")
    c.execute("ANALYZE")
    c.commit()
    c.execute("VACUUM")
    c.close()
    os.replace(DIST + ".tmp", DIST)
    return rows


def git(*a, cwd=None):
    # 토큰은 주소에 넣지 않고 헤더로 (오류 메시지·프로세스 목록에 남지 않게)
    tok = os.environ.get("GITHUB_TOKEN", "")
    auth = base64.b64encode(("x-access-token:" + tok).encode()).decode()
    subprocess.run(["git", "-c", "http.https://github.com/.extraheader=Authorization: Basic " + auth] + list(a),
                   cwd=cwd, check=True, stdout=subprocess.DEVNULL)


def publish(d, man, rows):
    tok = os.environ.get("GITHUB_TOKEN", "")
    if not tok:
        raise SystemExit("GITHUB_TOKEN 이 없습니다")
    if rows < int(man["actors"]) - 20:
        raise SystemExit("배우 수가 줄었습니다 (%d → %d). 게시하지 않음" % (man["actors"], rows))
    digest, size = sha256(DIST), os.path.getsize(DIST)
    tmp = os.path.join(DATA, "git_actor_db")
    shutil.rmtree(tmp, ignore_errors=True)
    url = "https://github.com/%s.git" % ASSET_REPO
    git("clone", "-q", "--depth", "1", "--branch", BRANCH, url, tmp)
    git("config", "user.name", "pkm-oracle", cwd=tmp)
    git("config", "user.email", "pkm-oracle@users.noreply.github.com", cwd=tmp)
    git("push", "-q", "--force", "origin", "HEAD:refs/heads/%s-prev" % BRANCH, cwd=tmp)   # 바로 전 판 보관
    git("checkout", "-q", "--orphan", "next", cwd=tmp)
    git("rm", "-q", "-rf", "--cached", ".", cwd=tmp)
    shutil.copyfile(DIST, os.path.join(tmp, "actor_ko_master.db"))
    git("add", "actor_ko_master.db", cwd=tmp)
    git("commit", "-q", "-m", "actor DB %s (오라클 자동 갱신 %d명)" % (digest[:12], rows), cwd=tmp)
    git("push", "-q", "--force", "origin", "next:refs/heads/%s" % BRANCH, cwd=tmp)
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp, capture_output=True, text=True).stdout.strip()
    shutil.rmtree(tmp, ignore_errors=True)
    raw = "https://raw.githubusercontent.com/%s/%s/actor_ko_master.db" % (ASSET_REPO, commit)
    for n in range(10):                                  # 올린 파일을 다시 받아 확인한 뒤에만 manifest 를 바꾼다
        try:
            if hashlib.sha256(B.http(raw, timeout=1800)).hexdigest() == digest:
                break
        except Exception:
            pass
        time.sleep(30)
    else:
        raise SystemExit("올린 DB 확인 실패 — manifest 는 그대로")
    cur = gh("/repos/%s/contents/%s" % (CODE_REPO, MANIFEST_PATH))
    mf = json.loads(base64.b64decode(cur["content"]))
    ts = now() + "Z"
    mf["updated_at"] = ts
    mf["actor"].update(version=ts, filename="actor_ko_master.db", size=size, sha256=digest, url=raw, actors=rows)
    gh("/repos/%s/contents/%s" % (CODE_REPO, MANIFEST_PATH), "PUT", {
        "message": "actor DB %s (오라클 자동 갱신, %d명)" % (digest[:12], rows), "sha": cur["sha"],
        "content": base64.b64encode((json.dumps(mf, ensure_ascii=False, indent=2) + "\n").encode()).decode()})
    shutil.copyfile(DIST, MASTER)
    meta(d, "base_sha", digest)
    meta(d, "local_added", 0)
    meta(d, "last_publish", int(time.time()))
    log("4. 게시 끝: %d명, sha %s" % (rows, digest[:12]))


def cmd_publish(force=False):
    d = work()
    man = sync_master(d)          # 그 사이 다른 곳에서 게시했으면 다시 받아 넣는다
    if man["sha256"] != meta(d, "base_sha"):
        cmd_merge()
    changed = int(meta(d, "local_added") or 0)
    days = float(os.environ.get("PUBLISH_DAYS", "7"))
    last = float(meta(d, "last_publish") or 0)
    if not changed:
        log("4. 게시: 바뀐 것 없음")
        return
    if not force and time.time() - last < days * 86400:
        log("4. 게시: %d개 바뀜, 다음 게시는 %s 이후" % (changed, time.strftime("%m-%d", time.localtime(last + days * 86400))))
        return
    rows = build_dist()
    if os.environ.get("PUBLISH", "0") != "1" and not force:
        log("4. 게시 안 함 (PUBLISH=0). 결과:", DIST, rows)
        return
    publish(d, man, rows)


def cmd_translate_flag():
    """번역이 사흘 밤째 안 되면 manifest 에 표시한다. PlexKM 설정 > 정보의 '배우 DB' 색이 바뀐다 (글은 없음, KM 12-31).
    상태가 바뀐 날에만 한 번 올린다. DB 의 sha 는 그대로라 기기가 DB 를 다시 받지 않는다."""
    d = work()
    ok = float(meta(d, "translate_ok") or 0)
    if os.environ.get("TRANSLATOR") != "gemini" or not any(pending(d)) or not ok:
        ok = time.time()
        meta(d, "translate_ok", int(ok))
    late = time.time() - ok > LATE_DAYS * 86400
    if late:
        log("번역이 멈춰 있음: 마지막으로 된 때", time.strftime("%m-%d %H:%M", time.localtime(ok)))
    if late == (meta(d, "translate_late") == "1") or os.environ.get("PUBLISH", "0") != "1":
        return
    try:
        cur = gh("/repos/%s/contents/%s" % (CODE_REPO, MANIFEST_PATH))
        mf = json.loads(base64.b64decode(cur["content"]))
        if late != (mf["actor"].get("translate_late") is True):
            if late:
                mf["actor"]["translate_late"] = True
            else:
                mf["actor"].pop("translate_late", None)
            gh("/repos/%s/contents/%s" % (CODE_REPO, MANIFEST_PATH), "PUT", {
                "message": "actor DB 번역 상태: %s" % ("멈춤" if late else "정상"), "sha": cur["sha"],
                "content": base64.b64encode((json.dumps(mf, ensure_ascii=False, indent=2) + "\n").encode()).decode()})
        meta(d, "translate_late", "1" if late else "0")
        log("번역 상태 표시:", "멈춤" if late else "정상")
    except Exception as e:                      # 못 올렸으면 내일 다시
        log("번역 상태를 올리지 못함:", type(e).__name__)


def cmd_status():
    d = work()
    for t in ("want", "found", "person", "wiki", "names", "names2", "bio", "items"):
        log(t, d.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0])
    for how, n in d.execute("SELECT method, COUNT(*) FROM found GROUP BY method"):
        log("  찾기", how, n)
    log("번역 남음 (이름, 두 번째 의견, 소개)", pending(d))
    log("base_sha", meta(d, "base_sha")[:12], "게시 전 바뀜", meta(d, "local_added"), "마지막 게시",
        time.strftime("%Y-%m-%d %H:%M", time.localtime(float(meta(d, "last_publish") or 0))))


def main():
    a = sys.argv[1:] or ["status"]
    if a[0] == "collect":
        cmd_collect()
    elif a[0] == "need-translate":
        sys.exit(0 if any(pending(work())) else 1)
    elif a[0] == "translate":
        cmd_translate()
    elif a[0] == "translate-gemini":
        sys.exit(cmd_translate_gemini())
    elif a[0] == "merge":
        cmd_merge()
    elif a[0] == "publish-if-due":
        cmd_publish()
    elif a[0] == "translate-flag":
        cmd_translate_flag()
    elif a[0] == "publish-now":
        cmd_publish(force=True)
    else:
        cmd_status()


if __name__ == "__main__":
    main()

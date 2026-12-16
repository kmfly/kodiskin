#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PKM 배우 DB 자동 갱신 (NAS Docker).

내 Plex 의 신규 배우 → TMDB · Wikidata → TranslateGemma 번역 → 마스터 DB 에 추가
→ 이름 검사 → kmfly/PKM-Ratings Release + kodiskin manifest 게시.

인기작·신작(PlexKM 신작 소식과 같은 TMDB 목록)의 출연진도 미리 추가하고,
번역이 미뤄졌던 배우 소개를 채운다.

    python update.py           매일 RUN_AT 에 실행 (컨테이너 기본)
    python update.py --check   연결 확인만
    python update.py --bio-test  보류 배우 50명에 채울 소개가 있는지 확인
    python update.py --once    지금 한 번 실행 (--publish-now 를 붙이면 게시 간격 무시)
"""
import base64, datetime, hashlib, json, os, re, shutil, sqlite3, subprocess, sys, time, traceback
import unicodedata, urllib.error, urllib.parse, urllib.request

ENV = os.environ.get
HERE = os.path.dirname(os.path.abspath(__file__))
DATA = ENV("DATA_DIR", "/data")
MASTER = os.path.join(DATA, "actor_ko_master.db")
STATE = os.path.join(DATA, "state.db")
DIST = os.path.join(DATA, "dist", "actor_ko_master.db")
MANIFEST_PATH = "Plexkm.KM/actor/manifest.json"
CODE_REPO = ENV("CODE_REPO", "kmfly/kodiskin")
ASSET_REPO = ENV("ASSET_REPO", "kmfly/PKM-Ratings")
UA = "PKM-ActorUpdater/1.0 (https://github.com/kmfly/kodiskin)"
HANGUL = re.compile("[가-힣]")


def log(*a):
    print(datetime.datetime.now().strftime("%m-%d %H:%M:%S"), *a, flush=True)


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def compact(s):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", str(s or "")).casefold())


def spaced(s):
    return " ".join(unicodedata.normalize("NFKC", str(s or "")).casefold().split())


class Unavailable(Exception):
    """번역기 등 잠시 못 쓰는 상태: 해당 배우는 다음에 다시."""


def request(url, method="GET", headers=None, data=None, timeout=60, raw=False, retries=3):
    h = {"User-Agent": UA, "Accept": "application/json"}
    h.update(headers or {})
    if isinstance(data, (dict, list)):
        data = json.dumps(data).encode("utf-8")
        h.setdefault("Content-Type", "application/json")
    for n in range(retries):
        try:
            req = urllib.request.Request(url, data=data, headers=h, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read()
            return body if raw else (json.loads(body.decode("utf-8")) if body else {})
        except urllib.error.HTTPError as e:
            if e.code != 429 and e.code < 500:
                raise
            if n == retries - 1:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if n == retries - 1:
                raise
        time.sleep(3 * (n + 1))


# ---------------------------------------------------------------- Plex
def plex(path, **params):
    url = ENV("PLEX_URL", "").rstrip("/") + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    return request(url, headers={"X-Plex-Token": ENV("PLEX_TOKEN", "")}).get("MediaContainer", {})


def plex_items():
    for sec in plex("/library/sections").get("Directory", []):
        if sec.get("type") not in ("movie", "show"):
            continue
        start = 0
        while True:
            page = plex("/library/sections/%s/all" % sec["key"],
                        **{"X-Plex-Container-Start": start, "X-Plex-Container-Size": 300})
            items = page.get("Metadata", [])
            for it in items:
                yield sec["type"], it
            start += len(items)
            if not items or start >= int(page.get("totalSize", start)):
                break


# ---------------------------------------------------------------- TMDB / Wikidata / 번역
def tmdb(path, **params):
    key = ENV("TMDB_API_KEY", "")
    headers = {}
    if key.startswith("eyJ"):
        headers["Authorization"] = "Bearer " + key
    else:
        params["api_key"] = key
    return request("https://api.themoviedb.org/3" + path + "?" + urllib.parse.urlencode(params), headers=headers)


def wikidata(qid):
    """(한글 이름, 국적 목록, 직업 목록)"""
    def entities(ids, props):
        q = urllib.parse.urlencode({"action": "wbgetentities", "ids": "|".join(ids), "props": props,
                                    "languages": "ko", "format": "json"})
        return request("https://www.wikidata.org/w/api.php?" + q).get("entities", {})
    ent = entities([qid], "labels|claims").get(qid, {})
    ko = ent.get("labels", {}).get("ko", {}).get("value", "")
    out = []
    for prop in ("P27", "P106"):
        ids = []
        for c in ent.get("claims", {}).get(prop, [])[:5]:
            v = c.get("mainsnak", {}).get("datavalue", {}).get("value", {})
            if isinstance(v, dict) and v.get("id"):
                ids.append(v["id"])
        labels = entities(ids, "labels") if ids else {}
        out.append([labels[i]["labels"]["ko"]["value"] for i in ids
                    if labels.get(i, {}).get("labels", {}).get("ko")])
    return ko, out[0], out[1]


def ollama(path, payload=None, timeout=60):
    url = ENV("OLLAMA_URL", "http://ollama:11434").rstrip("/") + path
    return request(url, method="POST" if payload is not None else "GET", data=payload, timeout=timeout)


def ensure_model():
    model = ENV("TRANSLATE_MODEL", "translategemma:4b")
    names = [m.get("name") for m in ollama("/api/tags").get("models", [])]
    if model not in names:
        log("번역 모델 내려받기", model, "(처음 한 번, 약 3GB)")
        ollama("/api/pull", {"model": model, "stream": False}, timeout=7200)


def translate(text, temperature=0):
    prompt = ("You are a professional English (en) to Korean (ko) translator. Your goal is to accurately convey "
              "the meaning and nuances of the original English text while adhering to Korean grammar, vocabulary, "
              "and cultural sensitivities.\nProduce only the Korean translation, without any additional "
              "explanations or commentary. Please translate the following English text into Korean:\n\n\n" + text)
    try:
        r = ollama("/api/chat", {"model": ENV("TRANSLATE_MODEL", "translategemma:4b"), "stream": False,
                                 "messages": [{"role": "user", "content": prompt}],
                                 "options": {"temperature": temperature, "num_ctx": 4096, "num_predict": 1500}},
                   timeout=1800)
    except Exception as e:
        raise Unavailable("번역기 오류: %s" % e)
    out = str(r.get("message", {}).get("content", "")).strip()
    if not out:
        raise Unavailable("번역 결과 없음")
    return out


# ---------------------------------------------------------------- 상태 / 수집
def state_db():
    c = sqlite3.connect(STATE)
    c.executescript(
        "CREATE TABLE IF NOT EXISTS items(rk TEXT PRIMARY KEY, updated TEXT);"
        "CREATE TABLE IF NOT EXISTS pending(key TEXT PRIMARY KEY, name TEXT, kind TEXT, tmdb TEXT,"
        " tries INTEGER DEFAULT 0, next_try TEXT DEFAULT '', note TEXT DEFAULT '',"
        " pid INTEGER DEFAULT 0, prio INTEGER DEFAULT 0);"
        "CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);")
    have = {r[1] for r in c.execute("PRAGMA table_info(pending)")}
    for col in ("pid", "prio"):
        if col not in have:
            c.execute("ALTER TABLE pending ADD COLUMN %s INTEGER DEFAULT 0" % col)
    return c


def meta_get(st, key):
    row = st.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else ""


def meta_set(st, key, value):
    with st:
        st.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, str(value)))


def known_names(master):
    names = {r[0] for r in master.execute("SELECT source_name_normalized FROM actors")}
    names.update(r[0] for r in master.execute("SELECT alias_compact FROM actor_alias"))
    return names


def collect(st, known):
    """새로 생겼거나 바뀐 Plex 작품에서 DB 에 없는 배우 이름을 대기 목록에 넣는다."""
    seen = dict(st.execute("SELECT rk, updated FROM items"))
    items = added = 0
    for kind, it in plex_items():
        rk, up = str(it.get("ratingKey")), str(it.get("updatedAt") or it.get("addedAt") or "")
        if seen.get(rk) == up:
            continue
        try:
            found = plex("/library/metadata/" + rk, includeGuids=1).get("Metadata", [])
        except Exception as e:
            log("작품 읽기 실패", rk, e)
            continue
        md = found[0] if found else {}
        tid = next((g["id"][7:].split("?")[0] for g in md.get("Guid", [])
                    if str(g.get("id", "")).startswith("tmdb://")), "")
        with st:
            for role in md.get("Role", []):
                name = str(role.get("tag") or "").strip()
                key = compact(name)
                if key and key not in known and tid:
                    added += st.execute("INSERT OR IGNORE INTO pending(key,name,kind,tmdb) VALUES(?,?,?,?)",
                                        (key, name, "tv" if kind == "show" else "movie", tid)).rowcount
            st.execute("INSERT OR REPLACE INTO items VALUES(?,?)", (rk, up))
        items += 1
        if items % 500 == 0:
            log("작품 %d개 확인, 새 배우 이름 %d" % (items, added))
    log("수집: 새로/바뀐 작품 %d, DB에 없는 이름 %d" % (items, added))


# PlexKM 신작 소식의 목록(trending_week, upcoming, on_the_air) + 인기작
LISTS = (("movie", "/trending/movie/week"), ("tv", "/trending/tv/week"), ("movie", "/movie/upcoming"),
         ("tv", "/tv/on_the_air"), ("movie", "/movie/popular"), ("tv", "/tv/popular"))


def collect_popular(st, master, known):
    """인기작·신작의 주요 출연진 중 DB 에 없는 배우. TMDB person id 를 알고 있으니 매칭이 필요 없다."""
    pages, top = int(ENV("POPULAR_PAGES", "3")), int(ENV("CAST_LIMIT", "10"))
    if pages <= 0:
        return
    have = {r[0] for r in master.execute("SELECT tmdb_id FROM actors")}
    seen = {r[0] for r in st.execute("SELECT rk FROM items WHERE rk LIKE 'tmdb:%'")}
    titles = added = 0
    for kind, path in LISTS:
        for page in range(1, pages + 1):
            try:
                results = tmdb(path, language="ko-KR", region="KR", page=page).get("results", [])
            except Exception as e:
                log("TMDB 목록 실패", path, e)
                break
            for it in results:
                rk = "tmdb:%s:%s" % (kind, it.get("id"))
                if rk in seen:
                    continue
                try:
                    credits = "/tv/%s/aggregate_credits" if kind == "tv" else "/movie/%s/credits"
                    cast = tmdb(credits % it["id"], language="en-US").get("cast", [])[:top]
                except Exception as e:
                    log("출연진 읽기 실패", rk, e)
                    continue
                with st:
                    for p in cast:
                        name = str(p.get("name") or "").strip()
                        key = compact(name)
                        if not key or p.get("id") in have:
                            continue
                        if key in known or compact(p.get("original_name")) in known:
                            continue
                        added += st.execute(
                            "INSERT OR IGNORE INTO pending(key,name,kind,tmdb,pid,prio) VALUES(?,?,?,?,?,1)",
                            (key, name, kind, str(it["id"]), p["id"])).rowcount
                    st.execute("INSERT OR REPLACE INTO items VALUES(?,?)", (rk, now()))
                seen.add(rk)
                titles += 1
    log("인기작·신작: 새 작품 %d, DB에 없는 배우 %d" % (titles, added))


def fill_bios(st, master):
    """번역이 미뤄졌던(deferred) 배우 소개를 채운다."""
    limit = int(ENV("BIO_PER_RUN", "100"))
    rows = master.execute("SELECT tmdb_id FROM actors WHERE biography_source='deferred' ORDER BY RANDOM() LIMIT ?",
                          (limit,)).fetchall()
    done = 0
    for (pid,) in rows:
        try:
            bio = str(tmdb("/person/%s" % pid, language="ko-KR").get("biography") or "").strip()
            source = "tmdb_ko"
            if not HANGUL.search(bio):
                text = str(tmdb("/person/%s" % pid, language="en-US").get("biography") or "").strip()
                bio, source = (translate(text[:2500]), "tmdb_en_translategemma") if text else ("", "none")
                if text and not HANGUL.search(bio):
                    bio = translate(text[:2500], temperature=0.4)
                if text and not HANGUL.search(bio):
                    log("번역 실패, 다음에 다시:", pid)
                    continue
        except Unavailable as e:
            log("소개 번역 중단 (다음에 이어서):", e)
            break
        except urllib.error.HTTPError as e:
            if e.code != 404:
                log("소개 읽기 실패", pid, e)
                continue
            bio, source = "", "none"
        except Exception as e:
            log("소개 읽기 실패", pid, e)
            continue
        with master:
            master.execute("UPDATE actors SET korean_biography=?, biography_source=?, updated_at=? WHERE tmdb_id=?",
                           (bio, source, now(), pid))
        done += 1
        if done % 20 == 0:
            log("소개 %d / %d" % (done, len(rows)))
    left = master.execute("SELECT COUNT(*) FROM actors WHERE biography_source='deferred'").fetchone()[0]
    log("소개 처리 %d, 남은 %d" % (done, left))
    return done


# ---------------------------------------------------------------- 매칭 / 추가
def match(name, kind, tid, cache):
    """작품의 출연진 안에서만 찾는다 (추측으로 연결하지 않음). (tmdb person id, 방법)"""
    if (kind, tid) not in cache:
        path = "/tv/%s/aggregate_credits" % tid if kind == "tv" else "/movie/%s/credits" % tid
        cast = []
        for lang in ("ko-KR", "en-US"):
            cast += tmdb(path, language=lang).get("cast", [])
        cache[(kind, tid)] = cast
    cast, key = cache[(kind, tid)], compact(name)
    for p in cast:
        if key in (compact(p.get("name")), compact(p.get("original_name"))):
            return p["id"], "exact_credit_name"
    ids = {p["id"] for p in cast}
    for p in tmdb("/search/person", query=name, language="ko-KR").get("results", [])[:8]:
        if p.get("id") in ids:
            return p["id"], "person_search_credit"
    return None, ""


def build_actor(pid, name, method):
    ko = tmdb("/person/%s" % pid, language="ko-KR", append_to_response="external_ids")
    en = tmdb("/person/%s" % pid, language="en-US")
    ext = ko.get("external_ids", {})
    aka = en.get("also_known_as") or ko.get("also_known_as") or []
    original = en.get("name") or ko.get("name") or name
    qid = ext.get("wikidata_id") or ""
    wko, countries, jobs = wikidata(qid) if qid else ("", [], [])

    korean = next((x for x in [wko, ko.get("name")] + aka + [name] if x and HANGUL.search(x)), "")
    if not korean:
        out = translate(original).splitlines()[0].strip(" .\"'")
        korean = out if HANGUL.search(out) and len(out) <= 40 else original

    bio, source = str(ko.get("biography") or "").strip(), "tmdb_ko"
    if not HANGUL.search(bio):
        text = str(en.get("biography") or "").strip()
        bio, source = (translate(text[:2500]), "tmdb_en_translategemma") if text else ("", "none")
        if bio and not HANGUL.search(bio):
            bio, source = "", "none"

    t = now()
    return {
        "source_name": name, "source_name_normalized": compact(name), "korean_name": korean,
        "original_name": original, "tmdb_id": pid, "birthday": en.get("birthday") or "",
        "deathday": en.get("deathday") or "", "place_of_birth": en.get("place_of_birth") or "",
        "profile_path": en.get("profile_path") or "", "also_known_as": json.dumps(aka, ensure_ascii=False),
        "known_for_department": en.get("known_for_department") or "", "gender": en.get("gender") or 0,
        "imdb_id": ext.get("imdb_id") or "", "wikidata_id": qid, "korean_biography": bio,
        "biography_source": source, "match_method": method, "source_work_count": 1,
        "created_at": t, "updated_at": t,
        "country_of_citizenship_json": json.dumps(countries, ensure_ascii=False) if qid else "",
        "occupations_json": json.dumps(jobs, ensure_ascii=False) if qid else "",
        "wikidata_ko_name": wko,
    }


def add_aliases(master, pid, pairs):
    for alias, source in pairs:
        if compact(alias):
            master.execute("INSERT OR IGNORE INTO actor_alias(tmdb_id,alias,alias_normalized,alias_compact,source)"
                           " VALUES(?,?,?,?,?)", (pid, alias, spaced(alias), compact(alias), source))


def add_actor(master, a):
    cols = [r[1] for r in master.execute("PRAGMA table_info(actors)") if r[1] in a]
    master.execute("INSERT INTO actors(%s) VALUES(%s)" % (",".join(cols), ",".join("?" * len(cols))),
                   [a[c] for c in cols])
    add_aliases(master, a["tmdb_id"],
                [(a["source_name"], "incremental_source"), (a["korean_name"], "korean_name"),
                 (a["original_name"], "incremental_original"), (a["wikidata_ko_name"], "incremental_wikidata_ko")]
                + [(x, "incremental_aka") for x in json.loads(a["also_known_as"])])


def process(st, master):
    limit = int(ENV("MAX_PER_RUN", "200"))
    rows = st.execute("SELECT key,name,kind,tmdb,tries,pid FROM pending WHERE next_try<=? ORDER BY prio, tries, rowid",
                      (now(),)).fetchall()
    cache, added, linked, handled = {}, 0, 0, 0
    for key, name, kind, tid, tries, known_pid in rows:
        if handled >= limit:
            break
        handled += 1
        try:
            pid, method = (known_pid, "exact_credit_name") if known_pid else match(name, kind, tid, cache)
            if not pid:
                raise LookupError("TMDB 출연진에서 못 찾음")
            with master:
                if master.execute("SELECT 1 FROM actors WHERE tmdb_id=?", (pid,)).fetchone():
                    add_aliases(master, pid, [(name, "incremental_source")])
                    linked += 1
                else:
                    add_actor(master, build_actor(pid, name, method))
                    added += 1
            with st:
                st.execute("DELETE FROM pending WHERE key=?", (key,))
        except Unavailable as e:
            log("중단 (다음에 이어서):", e)
            break
        except Exception as e:
            wait = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=min(90, 7 * (tries + 1)))
            with st:
                st.execute("UPDATE pending SET tries=tries+1, next_try=?, note=? WHERE key=?",
                           (wait.strftime("%Y-%m-%dT%H:%M:%S"), str(e)[:200], key))
        if handled % 20 == 0:
            log("처리 %d / %d (추가 %d)" % (handled, min(limit, len(rows)), added))
    log("추가 %d, 기존 배우에 별칭 %d, 남은 대기 %d" % (
        added, linked, st.execute("SELECT COUNT(*) FROM pending WHERE next_try<=?", (now(),)).fetchone()[0]))
    if added or linked:
        with master:
            n = master.execute("SELECT COUNT(*) FROM actors").fetchone()[0]
            na = master.execute("SELECT COUNT(*) FROM actor_alias").fetchone()[0]
            for k, v in (("actor_rows", n), ("unique_tmdb_ids", n), ("alias_rows", na), ("built_at_utc", now())):
                master.execute("INSERT OR REPLACE INTO actor_master_meta(key,value) VALUES(?,?)", (k, str(v)))
    return added + linked


# ---------------------------------------------------------------- GitHub
def gh(path, method="GET", data=None, headers=None, host="https://api.github.com", **kw):
    h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if ENV("GITHUB_TOKEN"):
        h["Authorization"] = "Bearer " + ENV("GITHUB_TOKEN")
    h.update(headers or {})
    return request(host + path, method=method, data=data, headers=h, **kw)


def remote_manifest():
    r = gh("/repos/%s/contents/%s" % (CODE_REPO, MANIFEST_PATH))
    return json.loads(base64.b64decode(r["content"]).decode("utf-8")), r["sha"]


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def sync_master(st):
    """처음 실행이거나 게시본이 밖에서 바뀌었으면 게시본을 마스터로 받는다."""
    man, _ = remote_manifest()
    entry = man["actor"]
    if os.path.isfile(MASTER) and meta_get(st, "remote_sha") == entry["sha256"]:
        return man
    log("게시된 DB 를 마스터로 받기 (배우 %s)" % entry.get("actors"))
    body = request(entry["url"], raw=True, timeout=900, headers={"Accept": "application/octet-stream"})
    if hashlib.sha256(body).hexdigest() != entry["sha256"]:
        raise RuntimeError("내려받은 DB 의 sha256 이 manifest 와 다릅니다")
    backup()
    with open(MASTER + ".part", "wb") as f:
        f.write(body)
    os.replace(MASTER + ".part", MASTER)
    meta_set(st, "remote_sha", entry["sha256"])
    meta_set(st, "dirty", "")
    with st:  # 마스터가 바뀌었으니 작품을 다시 확인
        st.execute("DELETE FROM items")
    return man


def backup():
    if not os.path.isfile(MASTER):
        return
    d = os.path.join(DATA, "backup")
    os.makedirs(d, exist_ok=True)
    shutil.copy2(MASTER, os.path.join(d, "actor_ko_master_%s.db" % datetime.datetime.now().strftime("%Y%m%d_%H%M%S")))
    for old in sorted(os.listdir(d))[:-7]:
        os.remove(os.path.join(d, old))


# PlexKM 의 이름 조회문(COLLATE NOCASE, CAST)에 맞춘 색인. 기기에서 조회가 전체 훑기가 되지 않게.
INDEXES = (
    ("pkm_i_id_text", "actors(CAST(tmdb_id AS TEXT))"),
    ("pkm_i_src", "actors(source_name COLLATE NOCASE)"),
    ("pkm_i_srcn", "actors(source_name_normalized COLLATE NOCASE)"),
    ("pkm_i_ko", "actors(korean_name COLLATE NOCASE)"),
    ("pkm_i_orig", "actors(original_name COLLATE NOCASE)"),
    ("pkm_i_alias", "actor_alias(alias COLLATE NOCASE)"),
    ("pkm_i_aliasn", "actor_alias(alias_normalized COLLATE NOCASE)"),
    ("pkm_i_aliasc", "actor_alias(alias_compact COLLATE NOCASE)"),
)


def add_indexes(path):
    c = sqlite3.connect(path)
    with c:
        for name, target in INDEXES:
            c.execute("CREATE INDEX IF NOT EXISTS %s ON %s" % (name, target))
        c.execute("ANALYZE")
    c.close()


def build_dist():
    os.makedirs(os.path.dirname(DIST), exist_ok=True)
    shutil.copy2(MASTER, DIST)
    subprocess.run([sys.executable, os.path.join(HERE, "actor_name_fix.py"), DIST,
                    "--overrides", os.path.join(HERE, "actor_name_overrides.json"),
                    "--state", os.path.join(DATA, "name_state.json"),
                    "--report", os.path.join(DATA, "name_report.txt")], check=True)
    add_indexes(DIST)
    c = sqlite3.connect(DIST)
    if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise RuntimeError("배포본 손상")
    n = c.execute("SELECT COUNT(*) FROM actors").fetchone()[0]
    c.close()
    return n


def publish(st, man, count):
    before = int(man["actor"].get("actors") or 0)
    if count < before - 20:
        raise RuntimeError("배우 수가 줄어 게시하지 않음 (%d -> %d)" % (before, count))
    digest, size = sha256(DIST), os.path.getsize(DIST)
    tag = "actor-master-" + digest[:12]
    try:
        rel = gh("/repos/%s/releases/tags/%s" % (ASSET_REPO, tag))
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        rel = gh("/repos/%s/releases" % ASSET_REPO, "POST", {
            "tag_name": tag, "name": "PKM Actor Master " + digest[:12],
            "body": "Actors: %d / Size: %d / SHA256: %s" % (count, size, digest)})
    for a in rel.get("assets", []):
        if a["name"] == "actor_ko_master.db":
            gh("/repos/%s/releases/assets/%s" % (ASSET_REPO, a["id"]), "DELETE")
    with open(DIST, "rb") as f:
        asset = gh("/repos/%s/releases/%s/assets?name=actor_ko_master.db" % (ASSET_REPO, rel["id"]), "POST",
                   f.read(), {"Content-Type": "application/octet-stream"},
                   host="https://uploads.github.com", timeout=1800, retries=1)
    url = asset["browser_download_url"]
    got = request(url, raw=True, timeout=900, headers={"Accept": "application/octet-stream"})
    if hashlib.sha256(got).hexdigest() != digest:
        raise RuntimeError("올린 파일 검증 실패 - manifest 는 바꾸지 않음")
    stamp = now() + "Z"
    data = {"schema": 1, "updated_at": stamp,
            "actor": {"version": stamp, "filename": "actor_ko_master.db", "size": size,
                      "sha256": digest, "url": url, "actors": count}}
    _, blob = remote_manifest()
    gh("/repos/%s/contents/%s" % (CODE_REPO, MANIFEST_PATH), "PUT", {
        "message": "Update PKM actor master DB (%d actors, release %s)" % (count, tag),
        "content": base64.b64encode((json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode()).decode(),
        "sha": blob})
    backup()
    shutil.copy2(DIST, MASTER)
    meta_set(st, "remote_sha", digest)
    meta_set(st, "dirty", "")
    meta_set(st, "last_publish", now())
    log("게시 완료: 배우 %d, %s" % (count, tag))


# ---------------------------------------------------------------- 실행
def publish_due(st):
    """사용자 기기가 DB 를 자주 다시 받지 않게 PUBLISH_DAYS 일에 한 번만 게시."""
    last = meta_get(st, "last_publish")
    if not last:
        return True
    age = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - datetime.datetime.fromisoformat(last)
    return age >= datetime.timedelta(days=float(ENV("PUBLISH_DAYS", "7"))) - datetime.timedelta(hours=2)


def run_once(force=False):
    os.makedirs(DATA, exist_ok=True)
    st = state_db()
    man = sync_master(st)
    try:
        ensure_model()
    except Exception as e:
        log("번역기 준비 실패 (번역이 필요 없는 배우만 처리):", e)
    master = sqlite3.connect(MASTER)
    known = known_names(master)
    collect(st, known)
    collect_popular(st, master, known)
    backup()
    changed = process(st, master)
    changed += fill_bios(st, master)
    master.close()
    if changed:
        meta_set(st, "dirty", "1")
    if not meta_get(st, "dirty"):
        log("바뀐 것 없음")
        return
    count = build_dist()
    if ENV("PUBLISH", "0") != "1":
        log("PUBLISH=0: 게시하지 않음. 확인용 DB:", DIST, "배우", count)
        return
    if not force and not publish_due(st):
        log("게시 간격(%s일)이 안 됨: 모아서 다음에 게시" % ENV("PUBLISH_DAYS", "7"))
        return
    publish(st, man, count)


def bio_test(n=50):
    """보류 배우 표본에 TMDB 소개가 실제로 있는지만 센다. DB 는 바꾸지 않고 번역도 안 한다."""
    os.makedirs(DATA, exist_ok=True)
    sync_master(state_db())
    master = sqlite3.connect(MASTER)
    rows = master.execute("SELECT tmdb_id FROM actors WHERE biography_source='deferred' ORDER BY RANDOM() LIMIT ?",
                          (n,)).fetchall()
    count = {"한글 소개": 0, "영어 소개(번역 가능)": 0, "소개 없음": 0, "조회 실패": 0}
    for (pid,) in rows:
        try:
            if HANGUL.search(str(tmdb("/person/%s" % pid, language="ko-KR").get("biography") or "")):
                count["한글 소개"] += 1
            elif str(tmdb("/person/%s" % pid, language="en-US").get("biography") or "").strip():
                count["영어 소개(번역 가능)"] += 1
            else:
                count["소개 없음"] += 1
        except Exception as e:
            count["조회 실패"] += 1
            log("조회 실패", pid, e)
    log("보류 배우 표본 %d명:" % len(rows), ", ".join("%s %d" % kv for kv in count.items()))
    return 0


def check():
    ok = True
    for label, fn in (
        ("Plex", lambda: "%d개 라이브러리" % len(plex("/library/sections").get("Directory", []))),
        ("TMDB", lambda: tmdb("/person/31").get("name")),
        ("GitHub manifest", lambda: "배우 %s" % remote_manifest()[0]["actor"].get("actors")),
        ("GitHub 쓰기 권한", lambda: _write_access()),
        ("번역기", lambda: "모델 %d개" % len(ollama("/api/tags").get("models", []))),
    ):
        try:
            log("[O]", label, fn())
        except Exception as e:
            ok = False
            log("[X]", label, type(e).__name__, str(e)[:200])
    return 0 if ok else 1


def _write_access():
    if ENV("PUBLISH", "0") != "1":
        return "PUBLISH=0 (게시 안 함)"
    for repo in (CODE_REPO, ASSET_REPO):
        if not gh("/repos/" + repo).get("permissions", {}).get("push"):
            raise RuntimeError(repo + " 쓰기 권한 없음")
    return "확인"


def main():
    if "--check" in sys.argv:
        return check()
    if "--bio-test" in sys.argv:
        return bio_test()
    if "--once" in sys.argv:
        run_once(force="--publish-now" in sys.argv)
        return 0
    hour, minute = [int(x) for x in ENV("RUN_AT", "04:00").split(":")]
    while True:
        t = datetime.datetime.now()
        nxt = t.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if nxt <= t:
            nxt += datetime.timedelta(days=1)
        log("다음 실행", nxt.strftime("%m-%d %H:%M"))
        time.sleep((nxt - t).total_seconds())
        try:
            run_once()
        except Exception:
            log("실패:\n" + traceback.format_exc())


if __name__ == "__main__":
    sys.exit(main())

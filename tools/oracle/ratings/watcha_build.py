#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""왓챠피디아 평점 DB 만들기·게시 (오라클, 12-21 R859).

예전 NAS 의 PKM_Watcha_Master 를 대신한다 (NAS 스크립트는 랜섬웨어로 사라짐).
- 왓챠는 클라우드 IP 를 막는다(403) → 브라우저만 집 NAS 를 거쳐 나간다 (WATCHA_PROXY=socks5://<NAS Tailscale IP>:1080).
  오라클의 다른 통신은 그대로다.
- 기준 목록: 오라클 Plex 의 영화·드라마 (SKIP_SECTIONS 에 걸린 라이브러리는 뺀다, 기본: 성인·JAV).
- 지난 게시본(manifest 의 watcha) 위에 이어 쌓는다. 같은 작품 판단: TMDB 번호 → 같은 종류의 제목+연도.
  (플러그인도 rating_key 는 보지 않고 TMDB·제목·연도로 맞춘다)
- 하루 일:
  1) 새 작품 찾기 (NEW_LIMIT, 기본 600)
  2) 기존 평점 다시 받기 — 가장 오래된 것부터 REFRESH_LIMIT (기본 200), 하루 소량씩 순환
- 수집 로직은 검증된 fix11 그대로 (watcha_core_fix11.py). 드라마는 왓챠 t 코드로 찾는다.
- 게시: 평점 내용 지문(content_sha256)이 지난 게시본과 다를 때만. MATCHED 수가 지난 게시본의 95% 미만이면 게시하지 않음.
  Release watcha-vYYYY.MM.DD 에 올리고, 받아서 sha 를 맞춰 본 뒤 manifest.json 의 watcha 만 바꾼다.

명령: build / publish / run (build 후 PUBLISH=1 이면 publish) / status / test <제목> [연도] [movie|show] / probe
환경: GITHUB_TOKEN, PUBLISH(0/1), WATCHA_PROXY, PLEX_URL, PLEX_TOKEN, NEW_LIMIT, REFRESH_LIMIT,
      WATCHA_DELAY(기본 1.5), WATCHA_JITTER(기본 1.0), WATCHA_STALL_SEC(기본 600), WATCHA_CRAWL_HOURS(기본 3),
      RUN_SINCE(run_watcha.sh 가 넣음: 다시 시작할 때 이미 한 몫을 뺀다), SKIP_SECTIONS(쉼표, 기본 "성인,adult,jav,19금"), DATA_DIR(기본 /opt/pkm-ratings/data)
"""
from __future__ import print_function

import base64
import datetime
import hashlib
import json
import os
import random
import re
import shutil
import sqlite3
import sys
import threading
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import watcha_core_fix11 as W  # noqa: E402

DATA = os.environ.get("DATA_DIR", "/opt/pkm-ratings/data")
OUT = os.path.join(DATA, "watcha_rate_build.db")
REPO = "kmfly/PKM-Ratings"
PLEX_URL = os.environ.get("PLEX_URL", "http://127.0.0.1:32400").rstrip("/")
MIN_RATIO = 0.95
LOG = os.path.join(DATA, "watcha.log")


def log(*a):
    line = "%s [watcha] %s" % (time.strftime("%m-%d %H:%M:%S"), " ".join(str(x) for x in a))
    print(line, flush=True)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def env_int(k, d):
    try:
        return int(os.environ.get(k, d))
    except Exception:
        return d


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


# ------------------------------------------------------------------ GitHub
def gh(url, method="GET", data=None, ctype="application/json", raw=False, timeout=600):
    tok = os.environ.get("GITHUB_TOKEN", "")
    if not url.startswith("http"):
        url = "https://api.github.com" + url
    if isinstance(data, (dict, list)):
        data = json.dumps(data).encode()
    h = {"Accept": "application/vnd.github+json", "Content-Type": ctype, "User-Agent": "pkm-oracle"}
    if tok:
        h["Authorization"] = "Bearer " + tok
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
    return body if raw else (json.loads(body) if body else {})


def manifest():
    if os.environ.get("GITHUB_TOKEN"):
        cur = gh("/repos/%s/contents/manifest.json?ref=main" % REPO)
        return cur, json.loads(base64.b64decode(cur["content"]))
    with urllib.request.urlopen("https://raw.githubusercontent.com/%s/main/manifest.json?t=%d" % (REPO, time.time()), timeout=60) as r:
        return {}, json.loads(r.read())


# ------------------------------------------------------------------ Plex
def plex_token():
    t = os.environ.get("PLEX_TOKEN", "")
    if t:
        return t
    import glob
    for p in glob.glob("/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/Preferences.xml"):
        m = re.search(r'PlexOnlineToken="([^"]+)"', open(p, encoding="utf-8", errors="ignore").read())
        if m:
            return m.group(1)
    raise SystemExit("Plex 토큰이 없습니다 (PLEX_TOKEN 또는 Preferences.xml)")


def plex(path, **params):
    q = urllib.parse.urlencode(params)
    req = urllib.request.Request(PLEX_URL + path + ("?" + q if q else ""),
                                 headers={"X-Plex-Token": plex_token(), "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read()).get("MediaContainer") or {}


def plex_items():
    """-> (작품 목록, 뺀 라이브러리 번호 집합).  성인 라이브러리는 왓챠에 없고 DB 에도 넣지 않는다."""
    skip = [s.strip().lower() for s in os.environ.get("SKIP_SECTIONS", "성인,adult,jav,19금").split(",") if s.strip()]
    out, skipped = [], set()
    for d in plex("/library/sections").get("Directory") or []:
        kind = d.get("type")
        if kind not in ("movie", "show"):
            continue
        name = str(d.get("title") or "")
        if any(s in name.lower() for s in skip):
            log("라이브러리 건너뜀:", name)
            skipped.add("o%s" % d.get("key"))
            continue
        n0 = len(out)
        for m in plex("/library/sections/%s/all" % d.get("key"), includeGuids=1).get("Metadata") or []:
            tmdb = ""
            for g in m.get("Guid") or []:
                gid = str(g.get("id") or "")
                if gid.startswith("tmdb://"):
                    tmdb = gid[7:]
            if not m.get("title"):
                continue
            out.append({"rk": "o%s" % m.get("ratingKey"), "title": m.get("title") or "", "orig": m.get("originalTitle") or "",
                        "year": m.get("year"), "section": "o%s" % d.get("key"), "kind": kind, "tmdb": tmdb})
        log("라이브러리 %s (%s): %d" % (name, kind, len(out) - n0))
    return out, skipped


# ------------------------------------------------------------------ DB
def tkey(s):
    return re.sub(r"[\s\W_]+", "", (s or "").lower())


def ensure_base():
    """지난 게시본 위에서 시작. 이미 작업 DB 가 있으면 그대로 이어 간다."""
    if os.path.exists(OUT):
        return
    os.makedirs(DATA, exist_ok=True)
    _, mf = manifest()
    w = mf.get("watcha") or {}
    if not w.get("url"):
        raise SystemExit("manifest 에 watcha 가 없습니다")
    tmp = OUT + ".dl"
    urllib.request.urlretrieve(w["url"], tmp)
    if w.get("sha256") and sha256(tmp) != w["sha256"]:
        os.remove(tmp)
        raise SystemExit("지난 게시본 sha 가 다릅니다")
    os.replace(tmp, OUT)
    log("지난 게시본에서 시작:", w.get("version"), os.path.getsize(OUT))


def db():
    c = sqlite3.connect(OUT, timeout=60)
    cols = {r[1] for r in c.execute("PRAGMA table_info(watcha_ratings)")}
    if "media_type" not in cols:
        c.execute("ALTER TABLE watcha_ratings ADD COLUMN media_type TEXT DEFAULT 'movie'")
    if "tmdb_id" not in cols:
        c.execute("ALTER TABLE watcha_ratings ADD COLUMN tmdb_id TEXT")
    c.commit()
    return c


def add_new(c, items):
    by_tmdb, by_title = set(), set()
    for kind, tmdb, t, ot, y in c.execute("SELECT COALESCE(media_type,'movie'), COALESCE(tmdb_id,''), title, original_title, year FROM watcha_ratings"):
        if tmdb:
            by_tmdb.add((kind, tmdb))
        for x in (t, ot):
            if x:
                by_title.add((kind, tkey(x), str(y or "")))
    now = W.now_text()
    rows = []
    for it in items:
        if it["tmdb"] and (it["kind"], it["tmdb"]) in by_tmdb:
            continue
        y = str(it["year"] or "")
        if (it["kind"], tkey(it["title"]), y) in by_title or (it["orig"] and (it["kind"], tkey(it["orig"]), y) in by_title):
            continue
        rows.append((it["rk"], it["title"], it["orig"], it["year"], it["section"], it["kind"], it["tmdb"] or None, now))
        if it["tmdb"]:
            by_tmdb.add((it["kind"], it["tmdb"]))
        by_title.add((it["kind"], tkey(it["title"]), y))
    c.executemany("INSERT OR IGNORE INTO watcha_ratings(rating_key,title,original_title,year,section_id,media_type,tmdb_id,match_status,updated_at) "
                  "VALUES(?,?,?,?,?,?,?,'PENDING',?)", rows)
    c.execute("INSERT OR REPLACE INTO build_meta(key,value) VALUES('source_movie_count',?)", (str(len(items)),))
    c.execute("INSERT OR REPLACE INTO build_meta(key,value) VALUES('last_seeded_at',?)", (now,))
    c.execute("INSERT OR REPLACE INTO build_meta(key,value) VALUES('builder','oracle watcha_build.py R859')")
    c.commit()
    return len(rows)


# ------------------------------------------------------------------ 수집
def set_kind(kind):
    if kind == "show":
        W.CODE_PREFIX, W.MOVIE_LINK_SELECTOR = "t", 'a[href*="/ko/contents/t"]'
    else:
        W.CODE_PREFIX, W.MOVIE_LINK_SELECTOR = "m", 'a[href*="/ko/contents/m"]'


class Browser(object):
    def __init__(self):
        from playwright.sync_api import sync_playwright
        self.pw = sync_playwright().start()
        kw = {"headless": True, "args": ["--disable-blink-features=AutomationControlled", "--disable-dev-shm-usage", "--no-sandbox"]}
        proxy = os.environ.get("WATCHA_PROXY", "").strip()
        if proxy:
            kw["proxy"] = {"server": proxy}
        self.browser = self.pw.chromium.launch(**kw)
        self.ctx = self.page = None
        self.reset()

    def reset(self):
        for x in (self.page, self.ctx):
            try:
                x and x.close()
            except Exception:
                pass
        self.ctx = self.browser.new_context(viewport={"width": 1366, "height": 900}, locale="ko-KR", timezone_id="Asia/Seoul",
                                            user_agent=W.WATCHA_USER_AGENT, extra_http_headers=W.WATCHA_HEADERS)
        self.page = self.ctx.new_page()
        try:
            self.page.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
        except Exception:
            pass

    def probe(self):
        """첫 화면이 열리는지 (403 이면 중계가 안 된 것)."""
        r = self.page.goto("https://pedia.watcha.com/ko", wait_until="domcontentloaded", timeout=20000)
        st = r.status if r else 0
        return st

    def close(self):
        for x in (self.page, self.ctx, self.browser):
            try:
                x and x.close()
            except Exception:
                pass
        try:
            self.pw.stop()
        except Exception:
            pass


def pause(i):
    time.sleep(float(os.environ.get("WATCHA_DELAY", "1.5")) + random.random() * float(os.environ.get("WATCHA_JITTER", "1.0")))
    if i and i % 100 == 0:
        time.sleep(60)


STALL_EXIT = 75   # run_watcha.sh 가 이 값을 보면 새 브라우저로 이어서 다시 돌린다


class Watchdog(object):
    """한 작품에서 너무 오래 멈추면 프로세스를 끝낸다 (12-26: 크롬 페이지 프로세스가 사라지자
    시간 제한이 없는 content()/all() 이 답을 끝없이 기다려 28시간 멈춤). 저장은 작품마다 끝나 있어 이어서 할 수 있다."""
    def __init__(self):
        self.limit = env_int("WATCHA_STALL_SEC", 600)
        self.key, self.at, self.on = None, time.time(), True
        t = threading.Thread(target=self._run)
        t.daemon = True
        t.start()

    def beat(self, key):
        self.key, self.at = key, time.time()

    def stop(self):
        self.on = False

    def _run(self):
        while self.on:
            time.sleep(5)
            if self.on and time.time() - self.at > self.limit:
                log("멈춤 감지: %d초 동안 진행 없음 (%s) — 끝내고 새 브라우저로 이어서" % (self.limit, self.key))
                try:   # 같은 작품에서 또 멈추지 않게 순서를 뒤로
                    d = sqlite3.connect(OUT, timeout=10)
                    d.execute("UPDATE watcha_ratings SET updated_at=? WHERE rating_key=?", (W.now_text(), self.key))
                    d.commit()
                except Exception:
                    pass
                os._exit(STALL_EXIT)


def crawl(c, b):
    dog = Watchdog()
    try:
        _crawl(c, b, dog)
    finally:
        dog.stop()


def _crawl(c, b, dog):
    new_limit, ref_limit = env_int("NEW_LIMIT", 600), env_int("REFRESH_LIMIT", 200)
    since = os.environ.get("RUN_SINCE", "").strip()   # 'YYYY-MM-DD HH:MM:SS'
    end = time.time() + env_int("WATCHA_CRAWL_HOURS", 3) * 3600
    if since:
        end -= max(0, time.time() - time.mktime(time.strptime(since, "%Y-%m-%d %H:%M:%S")))
        done = c.execute("SELECT COUNT(*) FROM watcha_ratings WHERE updated_at>=? AND COALESCE(match_status,'PENDING')<>'PENDING'",
                         (since,)).fetchone()[0]
        if done:
            log("이어서: 이번에 이미 한 것", done)
            ref_limit = max(0, ref_limit - max(0, done - new_limit))
            new_limit = max(0, new_limit - done)
    timeout_ms = 10000
    todo = c.execute("SELECT rating_key,title,COALESCE(original_title,''),year,COALESCE(section_id,''),COALESCE(media_type,'movie') "
                     "FROM watcha_ratings WHERE match_status IS NULL OR match_status='PENDING' ORDER BY updated_at LIMIT ?",
                     (new_limit,)).fetchall()
    log("새 작품 찾기:", len(todo))
    stat, fail, t0 = {}, 0, time.time()
    for i, (rk, t, ot, y, sec, kind) in enumerate(todo, 1):
        if time.time() > end:
            log("시간 제한 — 남은 작품은 다음 날")
            break
        dog.beat(rk)
        if i % 25 == 0:
            b.reset()
        set_kind(kind)
        mv = W.MovieRow(rk, t, ot, W.safe_int_year(y), sec)
        try:
            rating, count, match, status, err = W.crawl_one(b.page, mv, timeout_ms)
        except Exception as e:  # noqa: BLE001
            rating, count, match, status, err = None, None, None, "ERROR", str(e)[:200]
        W.save_result(OUT, mv, rating, count, match, status, err)
        stat[status] = stat.get(status, 0) + 1
        fail = 0 if status in ("MATCHED", "RATING_MISSING", "NO_MATCH") else fail + 1
        if i % 50 == 0:   # R859c: 도는 중에도 진행이 보이게
            log("  새 작품 %d / %d %s (%d분)" % (i, len(todo), stat, (time.time() - t0) / 60))
        if fail >= 20:
            log("연속 실패 20번 — 멈춤 (왓챠 접속 확인)")
            break
        pause(i)
    log("새 작품 결과: %s (%d분)" % (stat, (time.time() - t0) / 60))

    rows = c.execute("SELECT rating_key,watcha_code,COALESCE(media_type,'movie') FROM watcha_ratings "
                     "WHERE match_status='MATCHED' AND COALESCE(watcha_code,'')<>'' ORDER BY updated_at LIMIT ?", (ref_limit,)).fetchall()
    n_ok = n_ch = fail = 0
    t0 = time.time()
    log("기존 평점 다시 받기 시작:", len(rows))
    for i, (rk, code, kind) in enumerate(rows, 1):
        if time.time() > end:
            log("시간 제한 — 남은 평점은 다음 날")
            break
        dog.beat(rk)
        if i % 25 == 0:
            b.reset()
        try:
            rating, count = W.fetch_movie_detail_rating(b.page, code, timeout_ms)
        except Exception:
            rating, count = None, None
        if rating is None:
            fail += 1
            c.execute("UPDATE watcha_ratings SET updated_at=? WHERE rating_key=?", (W.now_text(), rk))   # 다음 순환으로
            if fail >= 20:
                log("다시 받기 연속 실패 20번 — 멈춤")
                break
        else:
            fail = 0
            n_ok += 1
            old = c.execute("SELECT watcha_rating, watcha_count FROM watcha_ratings WHERE rating_key=?", (rk,)).fetchone()
            if old and (old[0] != rating or old[1] != count):
                n_ch += 1
            c.execute("UPDATE watcha_ratings SET watcha_rating=?, watcha_count=?, updated_at=? WHERE rating_key=?",
                      (rating, count, W.now_text(), rk))
        c.commit()
        if i % 50 == 0:
            log("  다시 받기 %d / %d 성공 %d (%d분)" % (i, len(rows), n_ok, (time.time() - t0) / 60))
        pause(i)
    log("기존 평점 다시 받기: %d / %d, 바뀜 %d (%d분)" % (n_ok, len(rows), n_ch, (time.time() - t0) / 60))


def build():
    ensure_base()
    W.init_build_db(OUT)
    c = db()
    items, skipped = plex_items()
    if skipped:   # R859: 전에 들어간 성인 라이브러리 행은 지운다
        q = ",".join("?" * len(skipped))
        n = c.execute("DELETE FROM watcha_ratings WHERE rating_key LIKE 'o%%' AND section_id IN (%s)" % q, tuple(skipped)).rowcount
        c.commit()
        if n:
            log("뺀 라이브러리 행 지움:", n)
    log("오라클 Plex 작품:", len(items), "새로 넣음:", add_new(c, items))
    b = Browser()
    try:
        st = b.probe()
        log("왓챠 첫 화면:", st, "(중계 %s)" % ("켬" if os.environ.get("WATCHA_PROXY") else "없음"))
        if st == 403 or st == 0:
            raise SystemExit("왓챠가 막았습니다 (%s). WATCHA_PROXY(NAS 중계)를 확인하세요" % st)
        crawl(c, b)
    finally:
        b.close()
        c.close()
    status()


# ------------------------------------------------------------------ 게시
def counts(path):
    c = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    try:
        return dict(c.execute("SELECT match_status, COUNT(*) FROM watcha_ratings GROUP BY match_status").fetchall())
    finally:
        c.close()


def content_sha(path):
    h = hashlib.sha256()
    c = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    try:
        for row in c.execute("SELECT COALESCE(media_type,'movie'),title,year,COALESCE(tmdb_id,''),COALESCE(watcha_code,''),"
                             "watcha_rating,watcha_count,match_status FROM watcha_ratings ORDER BY rating_key"):
            h.update(("\t".join("" if x is None else str(x) for x in row) + "\n").encode("utf-8"))
    finally:
        c.close()
    return h.hexdigest()


def snapshot():
    """WAL 없이 파일 하나로 (플러그인이 받는 형태)."""
    snap = os.path.join(DATA, "watcha_publish.db")
    if os.path.exists(snap):
        os.remove(snap)
    src = sqlite3.connect(OUT, timeout=60)
    dst = sqlite3.connect(snap)
    src.backup(dst)
    src.close()
    dst.execute("PRAGMA journal_mode=DELETE")
    if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise SystemExit("무결성 실패")
    # R859b: 플러그인(pkm_watcha_import.validate_watcha_source_db)은 PENDING 이 한 행이라도 있으면 DB 를 거부한다.
    #        아직 못 찾은 작품(PENDING·ERROR·TIMEOUT)은 게시본에서 뺀다 (작업 DB 에는 남아 다음 날 이어서 찾는다).
    n = dst.execute("DELETE FROM watcha_ratings WHERE COALESCE(match_status,'') NOT IN ('MATCHED','NO_MATCH','RATING_MISSING')").rowcount
    dst.commit()
    log("게시본에서 아직 못 찾은 작품 뺌:", n)
    cnt = dict(dst.execute("SELECT match_status, COUNT(*) FROM watcha_ratings GROUP BY 1").fetchall())
    total = sum(cnt.values())
    rel = dst.execute("SELECT COUNT(*) FROM watcha_ratings WHERE error='release_filename_skipped_for_metadata_rematch'").fetchone()[0]
    bad = dst.execute("SELECT COUNT(*) FROM watcha_ratings WHERE match_type='FALLBACK_TOP_YEAR'").fetchone()[0]
    # 플러그인 검사와 같은 조건
    if total < 10000 or cnt.get("MATCHED", 0) <= 0 or cnt.get("NO_MATCH", 0) <= 0 or rel <= 0 or bad:
        raise SystemExit("플러그인이 거부할 DB (전체 %d, %s, 파일이름행 %d, FALLBACK_TOP_YEAR %d)" % (total, cnt, rel, bad))
    dst.execute("VACUUM")
    dst.close()
    return snap


def publish(force=False):
    if not os.environ.get("GITHUB_TOKEN"):
        raise SystemExit("GITHUB_TOKEN 이 없습니다")
    snap = snapshot()
    cur, mf = manifest()
    old = mf.get("watcha") or {}
    csha = content_sha(snap)
    if not force and csha == old.get("content_sha256"):
        log("게시: 평점 내용이 지난 게시본과 같음 — 게시 안 함")
        return
    n = counts(snap)
    prev = int(old.get("matched") or 0)
    if not prev and old.get("url"):
        tmp = os.path.join(DATA, "prev_watcha.db")
        urllib.request.urlretrieve(old["url"], tmp)
        prev = counts(tmp).get("MATCHED", 0)
        os.remove(tmp)
    if prev and n.get("MATCHED", 0) < prev * MIN_RATIO:
        raise SystemExit("평점 있는 작품이 줄었습니다 (%d → %d). 게시하지 않음" % (prev, n.get("MATCHED", 0)))
    ver = time.strftime("%Y.%m.%d")
    tag = "watcha-v" + ver
    try:
        gh("/repos/%s/releases/tags/%s" % (REPO, tag))
        tag, ver = "%s-%s" % (tag, time.strftime("%H%M")), ver + "-" + time.strftime("%H%M")
    except Exception:
        pass
    rel = gh("/repos/%s/releases" % REPO, "POST", {"tag_name": tag, "target_commitish": "main", "name": tag,
                                                   "body": "왓챠 평점 DB (오라클 자동 수집) 평점 %d, 못 찾음 %d" % (n.get("MATCHED", 0), n.get("NO_MATCH", 0))})
    digest, size = sha256(snap), os.path.getsize(snap)
    with open(snap, "rb") as f:
        asset = gh("https://uploads.github.com/repos/%s/releases/%s/assets?name=watcha_rate_build.db" % (REPO, rel["id"]),
                   "POST", f.read(), ctype="application/octet-stream")
    url = asset["browser_download_url"]
    for _ in range(10):                            # 올린 파일을 다시 받아 맞춘 뒤에만 manifest 를 바꾼다
        try:
            with urllib.request.urlopen(url, timeout=600) as r:
                if hashlib.sha256(r.read()).hexdigest() == digest:
                    break
        except Exception:
            pass
        time.sleep(20)
    else:
        raise SystemExit("올린 DB 확인 실패 — manifest 는 그대로")
    cur, mf = manifest()                           # 그 사이 다른 항목이 바뀌었을 수 있어 다시 읽는다
    mf["watcha"] = {"version": ver, "filename": "watcha_rate_build.db", "url": url, "sha256": digest, "size": size,
                    "content_sha256": csha, "matched": n.get("MATCHED", 0)}
    mf["updated_at"] = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    gh("/repos/%s/contents/manifest.json" % REPO, "PUT", {
        "message": "watcha %s (오라클 자동 수집, 평점 %d)" % (ver, n.get("MATCHED", 0)), "sha": cur["sha"], "branch": "main",
        "content": base64.b64encode((json.dumps(mf, ensure_ascii=False, indent=2) + "\n").encode()).decode()})
    log("게시 끝: %s 평점 %d sha %s" % (tag, n.get("MATCHED", 0), digest[:12]))


def status():
    if not os.path.exists(OUT):
        print("작업 DB 없음")
        return
    c = sqlite3.connect("file:%s?mode=ro" % OUT, uri=True)
    print("작업 DB:", OUT, os.path.getsize(OUT))
    print("상태:", c.execute("SELECT COALESCE(media_type,'movie'), match_status, COUNT(*) FROM watcha_ratings GROUP BY 1,2").fetchall())
    print("가장 오래된 갱신:", c.execute("SELECT MIN(updated_at) FROM watcha_ratings WHERE match_status='MATCHED'").fetchone()[0])
    c.close()


def test(title, year=None, kind="movie"):
    b = Browser()
    try:
        print("첫 화면:", b.probe())
        set_kind(kind)
        mv = W.MovieRow("test", title, "", W.safe_int_year(year), "")
        print(W.crawl_one(b.page, mv, 10000))
    finally:
        b.close()


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "build":
        build()
    elif cmd == "publish":
        publish(force="--force" in sys.argv)
    elif cmd == "run":
        build()
        if os.environ.get("PUBLISH", "0") == "1":
            publish()
        else:
            log("PUBLISH=0 — 만들기만 함")
    elif cmd == "test":
        test(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None, sys.argv[4] if len(sys.argv) > 4 else "movie")
    elif cmd == "probe":
        b = Browser()
        try:
            print("왓챠 첫 화면:", b.probe())
        finally:
            b.close()
    else:
        status()


if __name__ == "__main__":
    main()

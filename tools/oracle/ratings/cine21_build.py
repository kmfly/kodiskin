#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""씨네21 평점 DB 만들기·게시 (오라클, 12-20 R820).

예전 NAS 의 PKM_Cine21_Master 를 대신한다 (NAS 스크립트는 사라짐).
- 씨네21 평점 목록(전문가·관객 × 최신순·높은순·많은순 = 6가지)을 1쪽부터 끝까지 받는다.
  요청 사이 1초 (CINE21_DELAY). 한 쪽이 실패하면 3번까지 다시.
- 플러그인이 받는 형식(cine21_rate_build.db) 그대로: cine21_order_pages / cine21_page_status /
  cine21_point_sources / cine21_ratings + 색인.
- 평점 내용 지문(content_sha256)이 지난 게시본과 같으면 게시하지 않는다 (플러그인은 sha 가 바뀌면 전체를 다시 가져온다).
- 영화 수가 지난 게시본의 95% 미만이면 게시하지 않는다 (사이트가 일부만 응답한 경우).
- 게시: PKM-Ratings Release cine21-vYYYY.MM.DD 에 올리고, 받아서 sha 를 맞춰 본 뒤 manifest.json 의 cine21 만 바꾼다.

명령: build / publish / run (build 후 PUBLISH=1 이면 publish) / status
환경: GITHUB_TOKEN, PUBLISH(0/1), CINE21_DELAY(초, 기본 1.0), DATA_DIR(기본 /opt/pkm-ratings/data)
"""
from __future__ import print_function

import datetime
import hashlib
import html
import json
import os
import re
import shutil
import sqlite3
import sys
import time
import urllib.parse
import urllib.request

DATA = os.environ.get("DATA_DIR", "/opt/pkm-ratings/data")
OUT = os.path.join(DATA, "cine21_rate_build.db")
WORK = OUT + ".work"
REPO = "kmfly/PKM-Ratings"
POINT_URL = "https://cine21.com/movie/point/list_items"
ORDERS = (("review20_dt", "최신순-전문가"), ("review20_avg", "높은순-전문가"), ("review20_cnt", "많은순-전문가"),
          ("nz_dt", "최신순-관객"), ("nz_avg", "높은순-관객"), ("nz_cnt", "많은순-관객"))
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
MIN_RATIO = 0.95

SCHEMA = """
CREATE TABLE cine21_order_pages (
            order_name TEXT PRIMARY KEY,
            order_label TEXT,
            last_page INTEGER,
            page1_count INTEGER,
            fetched_at TEXT
        );
CREATE TABLE cine21_page_status (
            order_name TEXT,
            source_page INTEGER,
            status TEXT,
            row_count INTEGER,
            error_message TEXT,
            started_at TEXT,
            finished_at TEXT,
            PRIMARY KEY (order_name, source_page)
        );
CREATE TABLE cine21_point_sources (
            order_name TEXT,
            order_label TEXT,
            last_page INTEGER,
            source_page INTEGER,
            source_rank INTEGER,
            movie_id TEXT,
            title TEXT,
            critic_rating REAL,
            audience_rating REAL,
            image TEXT,
            fetched_at TEXT,
            PRIMARY KEY (order_name, source_page, movie_id)
        );
CREATE TABLE cine21_ratings (
            movie_id TEXT PRIMARY KEY,
            title TEXT,
            critic_rating REAL,
            audience_rating REAL,
            image TEXT
        );
CREATE INDEX idx_cine21_sources_movie_id ON cine21_point_sources(movie_id);
CREATE INDEX idx_cine21_sources_order_page ON cine21_point_sources(order_name, source_page);
CREATE INDEX idx_cine21_ratings_title ON cine21_ratings(title);
CREATE INDEX idx_cine21_ratings_critic ON cine21_ratings(critic_rating);
CREATE INDEX idx_cine21_ratings_audience ON cine21_ratings(audience_rating);
"""


def log(*a):
    print(time.strftime("%m-%d %H:%M:%S"), *a, flush=True)


def now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ------------------------------------------------------------------ 수집
_ITEM = re.compile(r'<div class="list_with_upthumb_item">(.*?)</a>', re.S)
_ID = re.compile(r'movie_id=(\d+)')
_TITLE = re.compile(r'<p class="title">(.*?)</p>', re.S)
_IMG = re.compile(r'<img[^>]+src="([^"]+)"')
_STAR = re.compile(r'<span class="star_title">\s*(전문가|관객)\s*</span>.*?<p class="num">\s*([0-9.]*)\s*</p>', re.S)


def parse(page_html):
    out = []
    for block in _ITEM.findall(page_html or ""):
        m = _ID.search(block)
        if not m:
            continue
        t = _TITLE.search(block)
        title = html.unescape(re.sub(r"<[^>]+>", "", t.group(1))).strip() if t else ""
        img = _IMG.search(block)
        critic = audience = None
        for who, num in _STAR.findall(block):
            try:
                v = float(num) if num else None
            except ValueError:
                v = None
            if who == "전문가":
                critic = v
            else:
                audience = v
        out.append({"movie_id": m.group(1), "title": title, "critic": critic, "audience": audience,
                    "image": img.group(1) if img else ""})
    return out


def fetch(order, page, timeout=20):
    body = urllib.parse.urlencode({"order": order, "p": str(page)}).encode()
    req = urllib.request.Request(POINT_URL, data=body, headers={
        "User-Agent": UA, "Referer": "https://cine21.com/movie/point/",
        "X-Requested-With": "XMLHttpRequest",
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def build():
    os.makedirs(DATA, exist_ok=True)
    delay = float(os.environ.get("CINE21_DELAY", "1.0"))
    if os.path.exists(WORK):
        os.remove(WORK)
    c = sqlite3.connect(WORK)
    c.executescript(SCHEMA)
    errors = 0
    t0 = time.time()
    for order, label in ORDERS:
        page, last, page1 = 1, 0, 0
        empty = 0
        while True:
            started = now()
            rows, err = None, ""
            for attempt in range(3):
                try:
                    rows = parse(fetch(order, page))
                    break
                except Exception as exc:
                    err = str(exc)[:200]
                    time.sleep(5 * (attempt + 1))
            if rows is None:
                errors += 1
                c.execute("INSERT OR REPLACE INTO cine21_page_status VALUES(?,?,?,?,?,?,?)",
                          (order, page, "ERROR", 0, err, started, now()))
                if errors > 50:
                    c.commit()
                    raise SystemExit("오류가 너무 많음 (%d) — 그만둠, 게시 안 함" % errors)
                page += 1
                time.sleep(delay)
                continue
            if not rows:
                empty += 1
                if empty >= 2:
                    break
                page += 1
                time.sleep(delay)
                continue
            empty = 0
            last = page
            if page == 1:
                page1 = len(rows)
            ts = now()
            for rank, r in enumerate(rows, 1):
                c.execute("INSERT OR REPLACE INTO cine21_point_sources VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                          (order, label, 0, page, rank, r["movie_id"], r["title"], r["critic"], r["audience"],
                           r["image"], ts))
            c.execute("INSERT OR REPLACE INTO cine21_page_status VALUES(?,?,?,?,?,?,?)",
                      (order, page, "OK", len(rows), "", started, ts))
            if page % 100 == 0:
                c.commit()
                log("  %s %d쪽 (%.0f분)" % (order, page, (time.time() - t0) / 60))
            page += 1
            time.sleep(delay)
        c.execute("UPDATE cine21_point_sources SET last_page=? WHERE order_name=?", (last, order))
        c.execute("INSERT OR REPLACE INTO cine21_order_pages VALUES(?,?,?,?,?)", (order, label, last, page1, now()))
        c.commit()
        log("%s 끝: %d쪽" % (order, last))
    # 영화별로 합친다: 전문가 점수는 전문가 목록, 관객 점수는 관객 목록에서 (최신 수집분 우선)
    c.execute("""INSERT INTO cine21_ratings(movie_id,title,critic_rating,audience_rating,image)
        SELECT movie_id,
               (SELECT title FROM cine21_point_sources s2 WHERE s2.movie_id=s.movie_id AND title<>'' ORDER BY fetched_at DESC LIMIT 1),
               (SELECT critic_rating FROM cine21_point_sources s3 WHERE s3.movie_id=s.movie_id AND critic_rating IS NOT NULL ORDER BY fetched_at DESC LIMIT 1),
               (SELECT audience_rating FROM cine21_point_sources s4 WHERE s4.movie_id=s.movie_id AND audience_rating IS NOT NULL ORDER BY fetched_at DESC LIMIT 1),
               (SELECT image FROM cine21_point_sources s5 WHERE s5.movie_id=s.movie_id AND image<>'' ORDER BY fetched_at DESC LIMIT 1)
        FROM cine21_point_sources s GROUP BY movie_id""")
    c.commit()
    if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise SystemExit("무결성 검사 실패")
    c.execute("VACUUM")
    c.close()
    os.replace(WORK, OUT)
    n = stats(OUT)
    log("만들기 끝: 영화 %d (전문가 %d, 관객 %d), 쪽 오류 %d, %.0f분" % (n[0], n[1], n[2], errors, (time.time() - t0) / 60))


def stats(path):
    c = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    try:
        return c.execute("SELECT COUNT(*), SUM(critic_rating IS NOT NULL), SUM(audience_rating IS NOT NULL) "
                         "FROM cine21_ratings").fetchone()
    finally:
        c.close()


def content_sha(path):
    """평점 내용 지문: 영화 번호·제목·두 점수만 (수집 시각·순위는 뺌)."""
    h = hashlib.sha256()
    c = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    try:
        for row in c.execute("SELECT movie_id,title,critic_rating,audience_rating FROM cine21_ratings ORDER BY movie_id"):
            h.update(("%s\t%s\t%s\t%s\n" % row).encode("utf-8"))
    finally:
        c.close()
    return h.hexdigest()


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


# ------------------------------------------------------------------ 게시
def gh(url, method="GET", data=None, ctype="application/json", raw=False, timeout=600):
    tok = os.environ.get("GITHUB_TOKEN", "")
    if not url.startswith("http"):
        url = "https://api.github.com" + url
    if isinstance(data, (dict, list)):
        data = json.dumps(data).encode()
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer " + tok, "Accept": "application/vnd.github+json",
        "Content-Type": ctype, "User-Agent": "pkm-oracle"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
    return body if raw else (json.loads(body) if body else {})


def manifest():
    import base64
    cur = gh("/repos/%s/contents/manifest.json?ref=main" % REPO)
    return cur, json.loads(base64.b64decode(cur["content"]))


def publish(force=False):
    import base64
    if not os.environ.get("GITHUB_TOKEN"):
        raise SystemExit("GITHUB_TOKEN 이 없습니다")
    if not os.path.exists(OUT):
        raise SystemExit("만든 DB 가 없습니다")
    cur, mf = manifest()
    old = mf.get("cine21") or {}
    n = stats(OUT)
    csha = content_sha(OUT)
    if not force and csha == old.get("content_sha256"):
        log("게시: 평점 내용이 지난 게시본과 같음 — 게시 안 함")
        return
    prev_rows = int(old.get("movies") or 0)
    if not prev_rows and old.get("url"):
        tmp = os.path.join(DATA, "prev_cine21.db")
        urllib.request.urlretrieve(old["url"], tmp)
        prev_rows = stats(tmp)[0]
        os.remove(tmp)
    if prev_rows and n[0] < prev_rows * MIN_RATIO:
        raise SystemExit("영화 수가 줄었습니다 (%d → %d, %.0f%% 미만). 게시하지 않음" % (prev_rows, n[0], MIN_RATIO * 100))
    ver = time.strftime("%Y.%m.%d")
    tag = "cine21-v" + ver
    try:
        rel = gh("/repos/%s/releases/tags/%s" % (REPO, tag))
        tag = "%s-%s" % (tag, time.strftime("%H%M"))
        ver = ver + "-" + time.strftime("%H%M")
    except Exception:
        pass
    rel = gh("/repos/%s/releases" % REPO, "POST", {"tag_name": tag, "target_commitish": "main", "name": tag,
                                                   "body": "씨네21 평점 DB (오라클 자동 수집) 영화 %d편, 전문가 %d, 관객 %d" % n})
    digest, size = sha256(OUT), os.path.getsize(OUT)
    with open(OUT, "rb") as f:
        asset = gh("https://uploads.github.com/repos/%s/releases/%s/assets?name=cine21_rate_build.db" % (REPO, rel["id"]),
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
    mf["cine21"] = {"version": ver, "filename": "cine21_rate_build.db", "url": url, "sha256": digest,
                    "size": size, "content_sha256": csha, "movies": n[0]}
    mf["updated_at"] = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    gh("/repos/%s/contents/manifest.json" % REPO, "PUT", {
        "message": "cine21 %s (오라클 자동 수집, 영화 %d편)" % (ver, n[0]), "sha": cur["sha"], "branch": "main",
        "content": base64.b64encode((json.dumps(mf, ensure_ascii=False, indent=2) + "\n").encode()).decode()})
    shutil.copyfile(OUT, os.path.join(DATA, "cine21_published.db"))
    log("게시 끝: %s 영화 %d편 sha %s" % (tag, n[0], digest[:12]))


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
            log("PUBLISH=0 — 만들기만 함 (content_sha %s)" % content_sha(OUT)[:12])
    elif cmd == "test":                          # 한 쪽만 받아 보기
        rows = parse(fetch(sys.argv[2] if len(sys.argv) > 2 else "review20_avg", int(sys.argv[3]) if len(sys.argv) > 3 else 1))
        for r in rows:
            print(r)
    else:
        if os.path.exists(OUT):
            print("만든 DB:", OUT, stats(OUT), time.ctime(os.path.getmtime(OUT)))
        else:
            print("만든 DB 없음")


if __name__ == "__main__":
    main()

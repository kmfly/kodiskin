#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PKM actor Korean-name check and correction (R608).

Runs on every actor DB build, right before publishing.  It works on the
distribution copy (dist/actor_ko_master.db), so the raw master keeps its
data and the same rules are applied again to every newly added actor.

    python3 actor_name_fix.py DB [--overrides overrides.json] [--report report.txt]
                                 [--state state.json] [--dry-run]

Only actors.korean_name is changed (and wrongly matched rows are deleted).
source_name and actor_alias stay as they are: they are the match keys for
the spellings Plex sends (Plex itself sends names such as "대릴사바라").

Rules, in order (the first rule that gives a name wins):
  0. overrides.json            hand fixes by tmdb_id, or "delete": true
  1. weak short-name link      a 1-3 letter Latin Plex name that was only found
                               by person search and whose TMDb name is longer
                               (UL -> Damian Ul) is deleted
  2. initials                  "Michael J. Fox": keep J. in Latin letters
  3. literal translation       June->6월, Cook->요리하다, White->하얀색 ...:
                               the bad word is replaced by the sound spelling
  4. glued machine translation the original has spaces but the Korean name is
                               one long word: use the Wikidata Korean name when
                               its word count matches, else split by the
                               spellings learned from the other actors
Anything still suspicious is written to the report; actors added since the
last run are listed first.
"""
from __future__ import print_function

import argparse
import collections
import datetime
import json
import os
import re
import sqlite3
import sys
import unicodedata

VERSION = "R619"

HANGUL = re.compile(u"[가-힣]")
LATIN = re.compile(r"[A-Za-z]")
CJK = re.compile(u"[぀-ヿ一-鿿]")
INITIAL = re.compile(r"^(?:[A-Z]\.)+$|^[A-Z]\.[A-Z]\.?$")

# English name word -> Korean dictionary words a machine translation produces
# for it, and the sound spelling to use instead.
LITERAL = {
    "january": ([u"1월"], u"재뉴어리"), "april": ([u"4월"], u"에이프릴"),
    "may": ([u"5월"], u"메이"), "june": ([u"6월"], u"준"),
    "july": ([u"7월"], u"줄라이"), "august": ([u"8월"], u"오거스트"),
    "cook": ([u"요리하다", u"요리사", u"요리"], u"쿡"),
    "white": ([u"하얀색", u"흰색", u"하얀"], u"화이트"),
    "black": ([u"검은색", u"검정", u"검은"], u"블랙"),
    "brown": ([u"갈색"], u"브라운"), "green": ([u"녹색", u"초록"], u"그린"),
    "judge": ([u"판사"], u"저지"), "chosen": ([u"선택받은", u"선택된"], u"초즌"),
    "to": ([u"에게"], u""), "will": ([u"의지"], u"윌"), "rose": ([u"장미"], u"로즈"),
    "grace": ([u"은혜"], u"그레이스"), "hope": ([u"희망"], u"호프"),
    "mark": ([u"표시"], u"마크"), "hunter": ([u"사냥꾼"], u"헌터"),
    "joy": ([u"기쁨"], u"조이"), "faith": ([u"신앙", u"믿음"], u"페이스"),
    "dawn": ([u"새벽"], u"돈"), "storm": ([u"폭풍"], u"스톰"),
    "young": ([u"젊은"], u"영"),
    "little": ([u"작은"], u"리틀"), "rich": ([u"부자"], u"리치"),
    "fox": ([u"여우"], u"폭스"),
    "wolf": ([u"늑대"], u"울프"), 
    "rock": ([u"바위"], u"록"), 
    "baby": ([u"아기"], u"베이비"), "summer": ([u"여름"], u"서머"),
    "winter": ([u"겨울"], u"윈터"), 
    "angel": ([u"천사"], u"에인절"), "sky": ([u"하늘"], u"스카이"),
    "wood": ([u"나무"], u"우드"),
    
}
# Words that are never part of a person's name in a Korean display name.
GENERIC = sorted({w for bads, _ in LITERAL.values() for w in bads if len(w) >= 2}, key=len, reverse=True)
MONTH = re.compile(u"^(?:[1-9]|1[0-2])월")

# Romanized surnames written without spaces in Korean (Chinese, Vietnamese).
GLUED_OK = re.compile(r"^(?:wang|li|zhang|liu|chen|yang|huang|zhao|wu|zhou|xu|sun|ma|zhu|hu|guo|he|lin|luo|gao|"
                      r"zheng|liang|xie|song|tang|han|feng|deng|cao|peng|zeng|xiao|tian|dong|pan|yuan|cai|jiang|"
                      r"yu|du|ye|cheng|wei|su|lu|ding|ren|shen|yao|jin|fu|zhong|cui|tan|ouyang|hou|lam|wong|"
                      r"chan|leung|cheung|lau|ng|ho|tsang|kwok|yip|nguyen|tran|le|pham|hoang|phan|vu|vo|dang|"
                      r"bui|do|ngo|duong|ly|ju|zuo|ni|pei|qi|xi|chai|ai|bao|mo|yin|qin|kong|mao|shi|dai|fang|bai|xiong|jia|xia|gu|"
                      r"hao|shao|qian|wan|lei|kang|tao|yan|meng|long|wen|zou|qiu|fan|hong|lai|fei|ke|quan|ou|kim|lee|park|"
                      r"choi|jung|jeong|cho|jo|yoon|yun|jang|lim|im|oh|seo|shin|kwon|hwang|ahn|yoo|jeon|ko|moon|son|"
                      r"bae|baek|heo|nam|noh|ha|kwak|sung|cha|joo|woo|min|ryu|na|ji|uhm|eom|chae|won|bang|pyo|gong|"
                      r"hyun|ham|byun|yeo|choo|seok|seol|gil|yeon|myung|ki|ban|ra|geum|ok|yook|je|tak|eun|bong|sa|kan|kal|ga|kye|"
                      r"chang|chiang|chow|hsin|jiao|liao|miao|ming|teng|tong|kao|sze|ying|lü|zhai|chai)$", re.I)


def has_generic(ko):
    kw = words(ko)
    return bool(MONTH.match(ko or "")) or any(w in GENERIC for w in kw)


def east_asian(original, source=""):
    """Names written without spaces in Korean (Chinese, Korean, Vietnamese...)."""
    ws = words(original)
    if CJK.search(source or "") or CJK.search(original or ""):
        return True
    if any(GLUED_OK.match(w.strip(".,")) for w in ws):
        return True
    if any(re.search(r"[a-z]-[a-z]", w, re.I) for w in ws):          # Mi-youn, Kuo-Chu
        return True
    if re.search(u"[Ơ-ưẠ-ỹ]", original or ""):   # Vietnamese letters
        return True
    return False


def norm(s):
    return unicodedata.normalize("NFKC", s or u"").strip()


def words(s):
    return [w for w in re.split(r"\s+", norm(s)) if w]


def latin_words(s):
    return [w for w in re.split(r"[\s\-]+", norm(s).replace(",", " ")) if w]


def good_ko(s):
    s = norm(s)
    return bool(s) and bool(HANGUL.search(s)) and not CJK.search(s)


def learn_spellings(rows):
    """English word -> most common Korean word, from actors whose word counts match."""
    votes = collections.defaultdict(collections.Counter)
    for r in rows:
        ko = norm(r["korean_name"])
        if has_generic(ko):
            continue
        en, kw = words(r["original_name"]), words(ko)
        if len(en) < 2 or len(en) != len(kw) or not all(HANGUL.search(k) for k in kw):
            continue
        for e, k in zip(en, kw):
            if LATIN.search(e) and not INITIAL.match(e):
                votes[e.casefold()][k] += 1
    return {e: c.most_common(1)[0][0] for e, c in votes.items() if c.most_common(1)[0][1] >= 1}


def fix_initials(r):
    en = words(r["original_name"])
    if not any(INITIAL.match(w) for w in en):
        return None
    ko = norm(r["korean_name"])
    if all(w in ko for w in en if INITIAL.match(w)):
        return None
    # 1) Wikidata or the Plex spelling already written with the initials
    for cand in (r["wikidata_ko_name"], r["source_name"]):
        cand = norm(cand)
        if good_ko(cand) and " " in cand and all(w in cand.replace(" ", "") for w in en if INITIAL.match(w)):
            cand = re.sub(r"(?<=[A-Z]\.) (?=[A-Z]\.)", "", cand)
            if not has_generic(cand):
                return cand
    # 2) put the initials back in place of the translated letters
    kw = words(ko)
    if any(k.count(".") >= 2 and HANGUL.search(k) for k in kw):
        return None
    if len(kw) == len(en):
        return u" ".join(e if INITIAL.match(e) else k for e, k in zip(en, kw))
    rest = [e for e in en if not INITIAL.match(e)]
    if len(kw) == len(rest):
        out, it = [], iter(kw)
        for e in en:
            out.append(e if INITIAL.match(e) else next(it))
        return u" ".join(out)
    return None


def fix_literal(r, spell):
    ko = norm(r["korean_name"])
    if not ko:
        return None
    en = [w.casefold().strip(".,") for w in latin_words(r["original_name"])]
    new = ko
    for e in en:
        if e not in LITERAL:
            continue
        bads, good = LITERAL[e]
        good = spell.get(e, good) if e != "to" else good
        for b in sorted(bads, key=len, reverse=True):
            if b in new:
                new = new.replace(b, (good + u" ") if good else u"", 1)
                break
    new = re.sub(r"\s+", " ", new).strip()
    if new == ko:
        return None
    wd = norm(r["wikidata_ko_name"])
    if good_ko(wd) and len(words(wd)) == len(words(r["original_name"])) and not has_generic(wd):
        return wd
    return new


def fix_glued(r, spell):
    ko = norm(r["korean_name"])
    en = words(r["original_name"])
    if " " in ko or len(en) < 2 or not LATIN.search(r["original_name"] or ""):
        return None
    if not re.fullmatch(u"[가-힣]{4,}", ko):
        return None
    if east_asian(r["original_name"], r["source_name"]):
        return None
    wd = norm(r["wikidata_ko_name"])
    if good_ko(wd) and len(words(wd)) == len(en):
        return wd
    # split using the spellings learned from other actors
    parts, pos = [], 0
    for e in en[:-1]:
        k = spell.get(e.casefold())
        if not k or not ko.startswith(k, pos):
            return None
        parts.append(k)
        pos += len(k)
    if pos >= len(ko):
        return None
    parts.append(ko[pos:])
    return u" ".join(parts)


def weak_short_link(r):
    src = norm(r["source_name"])
    return (re.fullmatch(r"[A-Za-z]{1,3}", src or "") is not None
            and r["match_method"] == "person_search_credit"
            and re.sub(r"\W", "", norm(r["original_name"])).casefold() != src.casefold())


def suspicious(r):
    ko, en, wd = norm(r["korean_name"]), norm(r["original_name"]), norm(r["wikidata_ko_name"])
    why = []
    if not ko:
        return why
    if has_generic(ko):
        why.append(u"일반 단어")
    if LATIN.search(ko) and not all(INITIAL.match(w) or not LATIN.search(w) or w.isupper() for w in words(ko)):
        why.append(u"영문 섞임")
    asian = east_asian(en, r["source_name"])
    if len(words(en)) >= 2 and " " not in ko and LATIN.search(en) and not asian:
        why.append(u"띄어쓰기 없음")
    if any("." in k and HANGUL.search(k) for k in words(ko)) and not any(INITIAL.match(w) and w in ko for w in words(en)):
        why.append(u"이니셜을 한글로 씀")
    if good_ko(wd) and " " not in ko and len(words(wd)) >= 2 and not asian and wd.replace(" ", "") != ko:
        why.append(u"위키데이터와 다름(%s)" % wd)
    return why


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("db")
    ap.add_argument("--overrides", default="")
    ap.add_argument("--report", default="")
    ap.add_argument("--state", default="", help="JSON file that remembers the last run (kept outside the DB "
                    "so the published DB stays identical when nothing changed)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    ov = {}
    if a.overrides and os.path.isfile(a.overrides):
        with open(a.overrides, encoding="utf-8") as f:
            ov = {str(k): v for k, v in json.load(f).get("actors", {}).items()}

    con = sqlite3.connect(a.db)
    con.row_factory = sqlite3.Row
    meta = dict(con.execute("SELECT key, value FROM actor_master_meta").fetchall())
    state = {}
    if a.state and os.path.isfile(a.state):
        with open(a.state, encoding="utf-8") as f:
            state = json.load(f)
    last_run = state.get("last_run", "")
    rows = con.execute("SELECT tmdb_id, source_name, korean_name, original_name, wikidata_ko_name, "
                       "match_method, biography_source, created_at, updated_at FROM actors").fetchall()
    spell = learn_spellings(rows)

    changes, deletes = [], []
    for r in rows:
        tid = str(r["tmdb_id"])
        o = ov.get(tid)
        if o and o.get("delete"):
            deletes.append((tid, r["source_name"], r["korean_name"], "overrides"))
            continue
        if o and o.get("korean_name"):
            if norm(o["korean_name"]) != norm(r["korean_name"]):
                changes.append((tid, r["korean_name"], o["korean_name"], "overrides", r["original_name"]))
            continue
        if weak_short_link(r):
            deletes.append((tid, r["source_name"], r["korean_name"], "short_link"))
            continue
        if r["biography_source"] == "tmdb_ko":  # TMDb's own Korean name
            continue
        for rule, fn in (("initials", fix_initials), ("literal", lambda x: fix_literal(x, spell)),
                         ("glued", lambda x: fix_glued(x, spell))):
            new = fn(r)
            if new and norm(new) != norm(r["korean_name"]) and good_ko(new):
                changes.append((tid, r["korean_name"], new, rule, r["original_name"]))
                break

    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if not a.dry_run:
        with con:
            for tid, _old, new, _rule, _en in changes:
                con.execute("UPDATE actors SET korean_name=? WHERE CAST(tmdb_id AS TEXT)=?", (new, tid))
            for tid, *_ in deletes:
                con.execute("DELETE FROM actor_alias WHERE CAST(tmdb_id AS TEXT)=?", (tid,))
                con.execute("DELETE FROM actors WHERE CAST(tmdb_id AS TEXT)=?", (tid,))
            n = con.execute("SELECT COUNT(*) FROM actors").fetchone()[0]
            na = con.execute("SELECT COUNT(*) FROM actor_alias").fetchone()[0]
            for k, v in (("actor_rows", n), ("unique_tmdb_ids", n), ("alias_rows", na),
                         ("name_fix_version", VERSION),
                         ("name_fix_changed", len(changes)), ("name_fix_deleted", len(deletes))):
                con.execute("INSERT OR REPLACE INTO actor_master_meta(key, value) VALUES(?, ?)", (k, str(v)))

    # report: what was changed, then what still looks wrong (new actors first)
    dead = {d[0] for d in deletes}
    fixed = {c[0]: c[2] for c in changes}
    sus_new, sus_old = [], []
    for r in rows:
        tid = str(r["tmdb_id"])
        if tid in dead or tid in ov:  # in the overrides = a person already checked it
            continue
        rr = dict(r)
        rr["korean_name"] = fixed.get(tid, r["korean_name"])
        why = suspicious(rr)
        if why:
            is_new = bool(last_run) and str(r["updated_at"] or r["created_at"] or "") > last_run
            (sus_new if is_new else sus_old).append((tid, r["original_name"], rr["korean_name"], u", ".join(why)))
    by_rule = collections.Counter(c[3] for c in changes)
    lines = [u"PKM 배우 이름 검사 %s  %s%s" % (VERSION, now, u"  (시험 실행, DB 안 바뀜)" if a.dry_run else u""),
             u"수정 %d (%s) / 삭제 %d / 의심 새 배우 %d, 기존 %d" % (
                 len(changes), u", ".join(u"%s %d" % kv for kv in by_rule.items()), len(deletes),
                 len(sus_new), len(sus_old)),
             u"", u"[수정]"]
    lines += [u"%s\t%s\t%s -> %s\t(%s)" % (c[0], c[4], c[1], c[2], c[3]) for c in changes]
    lines += [u"", u"[삭제]"] + [u"%s\t%s\t%s\t(%s)" % d for d in deletes]
    lines += [u"", u"[의심 - 이번에 새로 들어온 배우]"] + [u"%s\t%s\t%s\t%s" % s for s in sus_new]
    lines += [u"", u"[의심 - 기존 배우]"] + [u"%s\t%s\t%s\t%s" % s for s in sus_old]
    text = u"\n".join(lines) + u"\n"
    if a.state and not a.dry_run:
        with open(a.state, "w", encoding="utf-8") as f:
            json.dump({"last_run": now, "version": VERSION, "changed": len(changes), "deleted": len(deletes),
                       "suspicious_new": len(sus_new)}, f, ensure_ascii=False, indent=1)
    if a.report:
        with open(a.report, "w", encoding="utf-8") as f:
            f.write(text)
    print(u"\n".join(lines[:2]))
    return 0


if __name__ == "__main__":
    sys.exit(main())

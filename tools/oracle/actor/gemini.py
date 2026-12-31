# -*- coding: utf-8 -*-
"""배우 이름·소개를 Gemini 무료 모델로 (KM 2026-12-31). Plex 를 멈추지 않고, 글만 주고받는다.

보내는 것: TMDB 에 공개된 배우 이름, 출생지, 영어 소개, 출연작의 한국 제목. 열쇠는 .env 의 GEMINI_API_KEY (KM 개인 무료 열쇠).
무료만 쓴다: 하루 한도가 차면 멈추고 다음 날 이어서 한다. 유료로 넘어가지 않는다.
모델이 없어졌거나 무료에서 빠졌을 때만 다음 모델로 넘어간다. .env 의 GEMINI_MODELS 로 바꿀 수 있다 (쉼표로 나눔, 무료 모델만).
"""
import http.client, json, os, re, threading, time, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor

import translator as T

MODELS = ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite")
BASE = "https://generativelanguage.googleapis.com/v1beta/models/"
GAP_S = 4.5                 # 무료는 1분에 15번까지
BUSY_S = (5, 15, 40, 60)    # 붐빈다는 답(503), 끊김: 이만큼 쉬고 다시
ASK_S = 150                 # 답 하나를 기다리는 시간
BIOS, NAMES, VOTES = 5, 30, 3

NAME_RULE = """You write foreign actors' names in Hangul for a Korean media app. For every person return id and name_ko.
Use the Hangul name Korean media already use for this person. If you do not know one, transliterate by the actual pronunciation in the person's own language (see birthplace), following 외래어 표기법.
Keep the word order of "name", except that Japanese, Chinese and Korean people are written family name first. "candidates" are earlier guesses: pick one if it is right, otherwise write the correct name.
Name only: Hangul and spaces. Initials stay as Latin capitals with periods (E.G. 마셜). No notes."""

BIO_RULE = """You translate actor biographies for a Korean media app. For every person return id and bio_ko.
1. Every sentence ends in the polite written style: 입니다, 했습니다, 있습니다. Never 이다, 했다.
2. Translate every sentence about the person. Leave out source notes ("From Wikipedia", "Description above from ...") and sentences that only repeat what was already said.
3. Titles of works: use the Korean title from "titles" only for that exact English title. Otherwise keep the title exactly as written in English. Never guess a Korean title, never put one work in place of another.
4. Call the person "name_ko" exactly. Other people and well-known characters: the usual Hangul spelling in Korean media; if unsure keep the English spelling.
5. A word or an award you are not sure how to write in Hangul stays in English. Never invent a Hangul spelling.
6. Keep every number, year and date, and what happened when. Heights in whole centimetres. Natural Korean word order, not word for word. Actresses are 배우.
7. Titles in double quotation marks. Plain text, no notes, no markdown.
Before answering, compare each sentence with the source and correct mistakes."""


class Stop(Exception):
    """오늘은 더 하지 않는다 (한도, 열쇠, 시간)."""


class Gemini:
    def __init__(self, log, limit=150, minutes=40):
        self.key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not self.key:
            raise Stop("GEMINI_API_KEY 가 없습니다 (.env)")
        self.log, self.limit, self.end = log, limit, time.monotonic() + minutes * 60
        self.models = [m for m in re.split(r"[,\s]+", os.environ.get("GEMINI_MODELS", "")) if m] or list(MODELS)
        self.sent = self.got = 0    # 보낸 횟수, 읽을 수 있는 답을 받은 횟수
        self.why = ""               # 멈춘 까닭. 다른 스레드도 이것을 보고 멈춘다
        self._lock, self._next = threading.Lock(), 0.0

    def _turn(self, wait=0.0):
        """차례를 기다린다. 한 번 보낼 때마다 센다."""
        with self._lock:
            if self.why:
                raise Stop(self.why)
            if self.sent >= self.limit:
                self.why = "정해 둔 %d번을 다 씀" % self.limit
                raise Stop(self.why)
            at = max(time.monotonic() + wait, self._next)
            if at > self.end:
                self.why = "정해 둔 시간이 다 됨"
                raise Stop(self.why)
            self._next = at + GAP_S
            self.sent += 1
        time.sleep(max(0.0, at - time.monotonic()))

    def _stop(self, why):
        self.why = self.why or why
        raise Stop(self.why)

    def _gone(self, model, why):
        """이 모델은 이제 못 쓴다. 다음 모델로. 남은 것이 없으면 멈춘다."""
        with self._lock:
            if model in self.models:                # 다른 스레드가 먼저 넘겼으면 그대로
                self.models.remove(model)
                self.log("  Gemini 모델 %s 를 쓸 수 없음 (%s). 다음 모델: %s" % (model, why, self.models[0] if self.models else "없음"))
            left = bool(self.models)
        if not left:
            self._stop("쓸 수 있는 Gemini 모델이 없음: .env 의 GEMINI_MODELS 에 지금 있는 무료 모델 이름을 적어 주세요")

    def ask(self, rule, people, field, think=False, temperature=0.2):
        """{id: 글}. 답이 깨졌거나 막혔으면 ValueError, 오늘 더 못 하면 Stop."""
        config = {"temperature": temperature, "responseMimeType": "application/json", "responseSchema": {
            "type": "ARRAY", "items": {"type": "OBJECT", "required": ["id", field],
                                       "properties": {"id": {"type": "INTEGER"}, field: {"type": "STRING"}}}}}
        if think:
            config["thinkingConfig"] = {"thinkingLevel": "high"}
        body = json.dumps({"systemInstruction": {"parts": [{"text": rule}]}, "generationConfig": config,
                           "contents": [{"role": "user", "parts": [{"text": json.dumps(people, ensure_ascii=False)}]}]}).encode("utf-8")
        wait, n = 0.0, 0
        while n <= len(BUSY_S):
            self._turn(wait)
            try:
                model = self.models[0]
            except IndexError:                      # 다른 스레드가 마지막 모델까지 지웠다
                self._stop("쓸 수 있는 Gemini 모델이 없음")
            why, wait = "", BUSY_S[min(n, len(BUSY_S) - 1)]
            n += 1
            try:
                q = urllib.request.Request(BASE + model + ":generateContent", body,
                                           {"Content-Type": "application/json", "x-goog-api-key": self.key})
                with urllib.request.urlopen(q, timeout=ASK_S) as r:
                    out = self._read(r.read(), people, field)
                self.got += 1
                return out
            except urllib.error.HTTPError as e:
                text = e.read().decode("utf-8", "replace")
                why = "HTTP %d" % e.code
                if e.code == 404 or (e.code == 429 and re.search(r"limit: 0\b", text)):      # 없어짐, 무료에서 빠짐
                    self._gone(model, why)
                    wait, n = 0.0, 0
                    continue
                if e.code == 429 and "PerDay" in text:
                    self._stop("오늘 무료 한도를 다 씀 (한국 시간 오후 5시쯤 다시 참)")
                if e.code == 429:
                    m = re.search(r'"retryDelay":\s*"(\d+)', text)
                    wait = min(90, int(m.group(1)) + 1) if m else 60
                elif e.code in (400, 401, 403):
                    self._stop("Gemini 가 거절함 (HTTP %d): 열쇠를 확인해 주세요" % e.code)
            except (OSError, http.client.HTTPException) as e:       # 끊김, 늦음
                why = type(e).__name__
            self.log("  Gemini %s, %d초 쉬고 다시" % (why, wait))
        raise ValueError("계속 답이 없음")

    @staticmethod
    def _read(raw, people, field):
        try:
            c = json.loads(raw.decode("utf-8"))["candidates"][0]
            rows = json.loads("".join(p.get("text", "") for p in c["content"]["parts"] if not p.get("thought")))
            ids = {p["id"] for p in people}
            return {int(r["id"]): str(r[field] or "").strip() for r in rows if int(r["id"]) in ids}
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as e:
            raise ValueError("읽을 수 없는 답 (%s)" % type(e).__name__)


def _parts(rows, size):
    return [rows[i:i + size] for i in range(0, len(rows), size)]


def _all(jobs, work):
    """세 갈래로 나눠 한다. 오늘 더 못 하게 되면 끝난 것까지만."""
    with ThreadPoolExecutor(3) as pool:
        return list(pool.map(work, jobs))


# ------------------------------------------------------------------ 이름
def good_name(x):
    return bool(x) and re.fullmatch(r"(?:[가-힣]+|(?:[A-Z]\.? ?)+)(?:[ \-](?:[가-힣]+|\d세|(?:[A-Z]\.?)+))*", x) is not None and re.search("[가-힣]", x) is not None


def tidy(x):
    return re.sub(r"\s+", " ", re.sub(r"[·・]", " ", str(x or ""))).strip(" .,\"'“”‘’`")


def norm(x):
    return re.sub(r"[\s\-.,'’]", "", x or "")


def _vote(g, people, votes):
    jobs = [(part[::-1] if n % 2 else part, (0.2, 0.7, 1.0)[n]) for n in range(VOTES) for part in _parts(people, NAMES)]

    def one(job):
        try:
            return g.ask(NAME_RULE, job[0], "name_ko", temperature=job[1])
        except Stop:
            return {}
        except ValueError as e:
            g.log("  이름 %d명 건너뜀: %s" % (len(job[0]), e))
            return {}
    for got in _all(jobs, one):
        for pid, x in got.items():
            if good_name(tidy(x)):
                votes[pid].append(tidy(x))


def _most(v):
    best = max(v, key=lambda x: sum(norm(x) == norm(y) for y in v)) if v else ""
    return best, sum(norm(best) == norm(y) for y in v)


def names(g, people):
    """people: [{id, name, birthplace, other, candidates}] -> {id: (이름, 같은 답 수)}.
    먼저 있던 후보를 보여 주면 그쪽으로 끌려간다(12-31 209명 시험). 그래서 후보 없이 세 번 묻고, 셋이 같으면 정한다.
    갈린 사람만 나온 답과 후보를 보여 주고 다시 세 번 묻는다. 그래도 갈리면 정하지 않고 다음에 다시 한다."""
    first, second, out = {p["id"]: [] for p in people}, {p["id"]: [] for p in people}, {}
    _vote(g, [{k: v for k, v in p.items() if k != "candidates"} for p in people], first)
    left = []
    for p in people:
        best, n = _most(first[p["id"]])
        if n == VOTES:
            out[p["id"]] = (best, n)
        elif first[p["id"]] or p.get("candidates"):
            left.append(dict(p, candidates=sorted(set(first[p["id"]]) | set(p.get("candidates") or []))))
    if left:
        g.log("  세 번 다 같음 %d, 갈려서 다시 물음 %d" % (len(out), len(left)))
        _vote(g, left, second)
        for p in left:
            best, n = _most(second[p["id"]])
            if n >= 2:
                out[p["id"]] = (best, n)
    return out


# ------------------------------------------------------------------ 소개
def wrong(en, ko):
    """소개로 쓰면 안 되는 까닭. 쓸 수 있으면 ''."""
    if re.search(r"번역문|번역본|번역하면|번역해 ?드|알려주신|영어 텍스트|다음은 .{0,12}번역", ko):
        return "덧붙임"
    why = T.problem(en, re.sub(r"귀하|질문|원문|번역|다음과 같습니다", "○○", ko))      # T 의 낱말 검사는 "복귀하지"도 거른다
    if why:
        return why
    said = re.sub(r"[\"“'‘][^\"”'’]*[\"”'’]", "", ko)             # 따온 말은 그 사람 말투 그대로
    if re.search(r"(?:[가-힣]다|[가-힣]음|[가-힣]함)\.(?:\s|$)", re.sub(r"니다\.", "", said)):
        return "말투"
    if re.search(r"\*\*|^#|```", ko):
        return "꾸밈 글자"
    gone = set(re.findall(r"\b(?:1[89]|20)\d\d\b", en)) - set(re.findall(r"(?:1[89]|20)\d\d", ko))
    if gone:
        return "연도 빠짐"
    new = set(re.findall(r"(?<!\d)(?:1[89]|20)\d\d(?!\d)", ko)) - set(re.findall(r"(?:1[89]|20)\d\d", en))
    short = {"%s%s" % (c, y) for c in ("19", "20") for y in re.findall(r"(?<!\d)(\d\d)(?!\d)", en)}      # 1983–86, '80s
    short |= {"19%d0" % n for n, w in enumerate(("twen", "thir", "for", "fif", "six", "seven", "eigh", "nine"), 2) if re.search(r"\b%st?ies\b" % w, en, re.I)}
    return "없던 연도" if new - short else ""


def _person(pid, p, name_ko, terms):
    text = T.clean(p.get("biography") or "")
    return {"id": pid, "name": p.get("name") or "", "name_ko": name_ko,
            "titles": {k: v for k, v in terms.items() if re.search(r"(?<![\w'])%s(?![\w'])" % re.escape(k), text)}, "bio": text}


def bios(g, rows, save):
    """rows: [(id, person, 한글 이름, 작품 제목)]. 끝난 사람마다 save(id, 소개, 성공, 초). 틀린 것은 혼자 한 번 더 묻는다."""
    people = [_person(*r) for r in rows]
    lock = threading.Lock()

    def one(part):
        t = time.time()
        try:
            try:
                got = g.ask(BIO_RULE, part, "bio_ko", think=True)
            except ValueError as e:
                g.log("  소개 %d명 묶음 실패: %s" % (len(part), e))
                got = {}
            for p in part:
                ko, sec = got.get(p["id"], ""), (time.time() - t) / len(part)
                why = wrong(p["bio"], ko)
                if why:
                    t2 = time.time()
                    try:
                        ko = g.ask(BIO_RULE + "\nThe last attempt was rejected: %s." % SAY.get(why, "it was incomplete"),
                                   [p], "bio_ko", think=True, temperature=0.4).get(p["id"], "")
                    except ValueError:
                        ko = ""
                    sec, why = sec + time.time() - t2, wrong(p["bio"], ko)
                if why:
                    g.log("  소개 못 씀 %d: %s" % (p["id"], why))
                with lock:
                    save(p["id"], "" if why else ko, 0 if why else 1, sec)
        except Stop:
            pass
    _all(_parts(people, BIOS), one)


SAY = {"말투": "sentences must end in 입니다/했습니다", "연도 빠짐": "a year from the source was missing", "없던 연도": "a year that is not in the source was added",
       "누락": "sentences were missing", "번역 안 됨": "too much was left in English", "꾸밈 글자": "markdown was used"}

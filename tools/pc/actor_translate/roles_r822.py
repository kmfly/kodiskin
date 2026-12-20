"""R822: 배역 이름 한글 번역 (집 PC GPU, 처음 한 번). 이후 새 작품 배역은 오라클이 맡는다.

입력: roles_input_r822.json  (오라클 Plex 에서 뽑은 영어 배역 {"roles": [[배역, 횟수], ...]}, 성인 라이브러리 제외)
출력: roles_r822.db
  part(src PK, ko, ok)      나눈 조각별 번역 (중단해도 이어서)
  role(src PK, ko, cnt)     원래 배역 → 한글 (끝날 때 만듦)
끝나면 roles_r822_done.flag. 게시 DB 는 건드리지 않음 (합치기·게시는 클라우드에서).

규칙 (모델 없이):
  Self / Himself / Herself / Themselves → 본인,  "Self - Host" → "본인 - " + 번역(Host)
  (voice) → (목소리), (archive footage) → (자료 화면), (uncredited) → 뺌,  "A / B" 는 나눠 번역
번역이 이상하면(한글 없음·설명 섞임·너무 김) 한 번 더, 그래도 이상하면 영어 그대로 둔다 (ko='').
많이 나오는 배역부터 번역하므로, 중간에 멈춰도 자주 보이는 것은 먼저 끝난다.

    python roles_r822.py          실행
    python roles_r822.py status   진행 상황
"""
import json, os, re, sqlite3, sys, threading, time
from concurrent.futures import ThreadPoolExecutor

import bulk as B
import translator as T

HERE = os.path.dirname(os.path.abspath(__file__))
INPUT = os.path.join(HERE, "roles_input_r822.json")
OUT = os.path.join(HERE, "roles_r822.db")
DONE = os.path.join(HERE, "roles_r822_done.flag")
MODEL = os.environ.get("ROLE_MODEL", "translategemma:12b")
WORKERS = int(os.environ.get("ROLE_WORKERS", "4"))

SELF = re.compile(r"^(self|himself|herself|themselves|themself|yourself)$", re.I)
SUFFIX = {"voice": "목소리", "archive footage": "자료 화면", "archival footage": "자료 화면", "uncredited": "",
          "credit only": "", "singing voice": "노래 목소리", "english version": "영어판", "english dub": "영어 더빙",
          "motion capture": "모션 캡처", "cameo": "카메오", "rumored": "", "scenes deleted": "삭제 장면"}
PAREN = re.compile(r"\s*\(([^()]*)\)\s*$")
CHATTER = re.compile(r"번역|원문|다음과|translation", re.I)


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def db():
    d = sqlite3.connect(OUT, check_same_thread=False)
    d.execute("CREATE TABLE IF NOT EXISTS part(src TEXT PRIMARY KEY, ko TEXT, ok INTEGER)")
    d.execute("CREATE TABLE IF NOT EXISTS role(src TEXT PRIMARY KEY, ko TEXT, cnt INTEGER)")
    return d


def split_role(role):
    """배역 → [(조각, 붙일 꼬리말)]. 조각이 '' 이면 규칙으로 끝난 것."""
    out = []
    for piece in [p.strip() for p in role.split(" / ") if p.strip()]:
        piece = re.sub(r"\s*\((?:as|credited as)\s[^()]*\)", "", piece, flags=re.I).strip()   # (as 다른 이름) 은 뺌
        tails = []
        while True:
            m = PAREN.search(piece)
            if not m:
                break
            key = m.group(1).strip().lower()
            if key in SUFFIX:
                if SUFFIX[key]:
                    tails.insert(0, "(%s)" % SUFFIX[key])
                piece = piece[:m.start()].strip()
            else:
                break
        head, rest = piece, ""
        m = re.match(r"^(self|himself|herself|themselves)\s*[-–:]\s*(.+)$", piece, re.I)
        if m:
            head, rest = "본인", m.group(2).strip()
        elif SELF.match(piece):
            head = "본인"
        out.append((head, rest, " ".join(tails)))
    return out


def parts_of(role):
    s = set()
    for head, rest, _t in split_role(role):
        if head and head != "본인":
            s.add(head)
        if rest:
            s.add(rest)
    return s


def good(en, ko):
    ko = (ko or "").strip()
    while True:
        k2 = ko.strip().strip('"\'“”‘’「」').strip().rstrip(".。").strip()
        if k2 == ko:
            break
        ko = k2
    if not ko or "\n" in ko or not re.search("[가-힣]", ko):
        return None
    if CHATTER.search(ko) and not CHATTER.search(en):
        return None
    if len(ko) > max(16, len(en) * 2.5):
        return None
    return ko


def compose(role, tr):
    out = []
    for head, rest, tails in split_role(role):
        h = head if head in ("본인", "") else (tr.get(head) or "")
        if head not in ("본인", "") and not h:
            return ""                         # 한 조각이라도 번역이 없으면 영어 그대로
        if rest:
            r = tr.get(rest) or ""
            if not r:
                return ""
            h = "%s - %s" % (h, r)
        out.append((h + (" " + tails if tails else "")).strip())
    return " / ".join(out)


def status():
    d = db()
    print("조각:", d.execute("SELECT COUNT(*), SUM(ok=1), SUM(ok=0) FROM part").fetchone(), "(전체, 성공, 실패)")
    print("배역:", d.execute("SELECT COUNT(*), SUM(ko<>'') FROM role").fetchone(), "(전체, 한글)")
    print("끝 표시:", os.path.exists(DONE))


def run():
    if not os.path.isfile(INPUT):
        raise SystemExit("roles_input_r822.json 이 없습니다")
    roles = json.load(open(INPUT, encoding="utf-8"))["roles"]
    d = db()
    have = {r[0] for r in d.execute("SELECT src FROM part")}
    order, seen = [], set()
    for role, cnt in roles:                    # 많이 나오는 배역의 조각부터
        for p in sorted(parts_of(role)):
            if p not in seen:
                seen.add(p)
                order.append(p)
    todo = [p for p in order if p not in have]
    log("배역 %d개 → 번역할 조각 %d개, 남은 %d개" % (len(roles), len(order), len(todo)))
    if todo:
        B.gpu()
        B.keep_awake()
        B.ensure(MODEL)
        ask = B.asker(MODEL)
        lock = threading.Lock()
        t0 = time.time()
        n = [0]

        def one(en):
            ko = None
            for temp in (0.0, 0.3):
                try:
                    ko = good(en, ask(en, temp))
                except Exception:
                    B.revive()
                    ko = None
                if ko:
                    break
            with lock:
                d.execute("INSERT OR REPLACE INTO part VALUES(?,?,?)", (en, ko or "", 1 if ko else 0))
                n[0] += 1
                if n[0] % 200 == 0:
                    d.commit()
                    el = time.time() - t0
                    log("  %d / %d  (%.2f초/개, 남은 약 %.0f분)" % (n[0], len(todo), el / n[0], el / n[0] * (len(todo) - n[0]) / 60))

        with ThreadPoolExecutor(WORKERS) as ex:
            list(ex.map(one, todo))
        d.commit()
    tr = {r[0]: r[1] for r in d.execute("SELECT src, ko FROM part WHERE ok=1")}
    d.execute("DELETE FROM role")
    d.executemany("INSERT INTO role VALUES(?,?,?)", [(role, compose(role, tr), cnt) for role, cnt in roles])
    d.commit()
    open(DONE, "w").close()
    log("끝")
    status()


if __name__ == "__main__":
    status() if sys.argv[1:2] == ["status"] else run()

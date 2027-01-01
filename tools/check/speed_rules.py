# -*- coding: utf-8 -*-
"""게시 전 점검 (R1050): 화면을 느리게 만드는 낯익은 잘못이 새로 들어왔는지 코드를 훑는다.

    python3 -I speed_rules.py <plugin.video.km 폴더>            새로 생긴 것이 있으면 1 로 끝난다: 게시하지 않는다
    python3 -I speed_rules.py <plugin.video.km 폴더> --accept   살펴본 뒤 지금 상태를 기준으로 적는다

찾는 것
  reread  기억해 두지 않고 부를 때마다 JSON 파일 전체를 읽는 함수
  uses    그런 함수를 부르는 함수 (읽는 함수는 그대로인데 부르는 곳이 늘어도 느려진다: 1.0.851 의 OTT 출연진)
  locked  잠금을 쥔 채 JSON 전체를 글자로 바꿔 쓰는 함수 (읽는 화면이 그동안 기다린다)
  queue   한 바퀴 돌 때마다 네트워크 답을 기다리는 반복문
기준 파일(speed_rules.json)에 있는 것은 작은 파일이거나 뒤에서만 도는 것이다. 느림 자체는 쉴드에서 시간을 재어 확인한다."""
import ast
import json
import os
import re
import sys

MEMO = re.compile(r"mtime|_mem|_memo|_kept|_held|_MEM|_CACHE is None|\[0\] is None|global |getattr\(self, \"_\w+\", None\)")
NET = {"urlopen", "open_url", "plex_request_xml", "ask", "ask_ko", "dir_fn", "person_works", "fetch_row", "_fetch_row", "fetch_all", "tmdb_matches", "it_search", "api_get"}


def name_of(call):
    return call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", "")


def scan(root):
    out, readers, funcs = set(), {}, []
    for folder, _d, files in os.walk(root):
        for f in sorted(x for x in files if x.endswith(".py")):
            path = os.path.join(folder, f)
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            for fn in (n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef)):
                text = ast.get_source_segment(src, fn) or ""
                calls = {name_of(c) for c in ast.walk(fn) if isinstance(c, ast.Call)}
                funcs.append((rel, fn.name, calls))
                if re.search(r"json\.load\(|load_json_dict\(|_load_json\(", text) and not MEMO.search(text):
                    out.add("reread %s %s" % (rel, fn.name))
                    readers.setdefault(fn.name, set()).add(rel)
                for w in (x for x in ast.walk(fn) if isinstance(x, ast.With)):
                    if any("lock" in ast.unparse(i.context_expr).lower() for i in w.items):
                        if any(isinstance(c, ast.Call) and ast.unparse(c.func) in ("json.dump", "json.dumps") for c in ast.walk(w)) and "replace" in calls | {"replace"} and re.search(r"open\(", ast.unparse(w)):
                            out.add("locked %s %s" % (rel, fn.name))
                for lp in (x for x in ast.walk(fn) if isinstance(x, (ast.For, ast.While, ast.ListComp))):
                    got = {name_of(c) for c in ast.walk(lp) if isinstance(c, ast.Call)} & NET
                    if got:
                        out.add("queue %s %s" % (rel, fn.name))
    where = {}
    for rel, name, _calls in funcs:
        where.setdefault(name, set()).add(rel)
    for rel, name, calls in funcs:
        for got in calls & set(readers):
            # 같은 이름이 여러 파일에 있으면 같은 파일 안에서만 그 함수로 본다
            if got != name and (rel in readers[got] or len(where[got]) == 1):
                out.add("uses %s %s > %s" % (rel, name, got))
    return out


def main():
    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "speed_rules.json")
    now = scan(sys.argv[1])
    if "--accept" in sys.argv:
        with open(base, "w", encoding="utf-8") as f:
            json.dump(sorted(now), f, ensure_ascii=False, indent=0)
        print("적음: %d" % len(now))
        return 0
    with open(base, encoding="utf-8") as f:
        known = set(json.load(f))
    for x in sorted(now - known):
        print("새로 생김: " + x)
    print("살펴본 것 %d, 새로 생긴 것 %d, 없어진 것 %d" % (len(now & known), len(now - known), len(known - now)))
    return 1 if now - known else 0


if __name__ == "__main__":
    sys.exit(main())

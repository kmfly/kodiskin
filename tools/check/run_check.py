# -*- coding: utf-8 -*-
"""게시 전 검사: Kodi 가 직접 실행하는 파일(RunScript)이 모듈을 불러올 수 있는가.

직접 실행된 파일은 애드온 폴더를 모른다. 'from resources.lib import ...' 를 쓰려면 그 앞에서 sys.path 에 넣어야 한다.
빠뜨리면 그 버튼이 조용히 듣지 않는다 (R900: 재생 중 백 버튼).
이 파일이 부르는 모듈이 다시 resources.lib 를 쓰는 경우도 같다 (R907: 재생 중 위·아래 키).

    python3 tools/check/run_check.py <plugin.video.km 폴더> [<스킨 폴더>]
"""
import ast
import glob
import os
import re
import sys

roots = sys.argv[1:]
plugin = roots[0]
called = set()
for root in roots:
    for path in glob.glob(os.path.join(root, "**", "*.*"), recursive=True):
        if path.endswith((".py", ".xml")):
            called.update(re.findall(r"RunScript\([^)\s]*?plugin\.video\.km/(resources/lib/\w+\.py)", open(path, encoding="utf-8", errors="ignore").read()))
lib = os.path.join(plugin, "resources", "lib")


def imports(path):
    """이 파일이 부르는 (같은 폴더 모듈 이름들, resources.lib 를 쓰는가). try 로 감싸 대신할 길이 있는 것은 뺀다."""
    names, uses = set(), False
    tree = ast.parse(open(path, encoding="utf-8-sig").read())
    soft = set()
    for node in ast.walk(tree):
        # 대신할 import 가 있어야 봐준다. 기록만 남기고 넘어가는 것은 그 일을 조용히 안 하게 된다 (R912: YouTube 막힘 검사)
        if isinstance(node, ast.Try) and any(isinstance(y, (ast.Import, ast.ImportFrom)) for h in node.handlers for x in h.body for y in ast.walk(x)):
            for x in node.body:
                soft.update(id(y) for y in ast.walk(x))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod.startswith("resources"):
                uses = uses or id(node) not in soft
                names.update(a.name for a in node.names) if mod == "resources.lib" else names.add(mod.split(".")[-1])
            elif "." not in mod:
                names.add(mod)
        elif isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
    return {n for n in names if os.path.exists(os.path.join(lib, n + ".py"))}, uses


def needs_root(name):
    """직접 실행되는 파일에서 이어 부르는 모듈 가운데 resources.lib 를 쓰는 첫 모듈."""
    seen, todo = set(), [name]
    while todo:
        n = todo.pop(0)
        if n in seen:
            continue
        seen.add(n)
        more, uses = imports(os.path.join(lib, n + ".py"))
        if uses:
            return n
        todo += sorted(more - seen)
    return ""


bad = 0
for name in sorted(called):
    path = os.path.join(plugin, name)
    if not os.path.exists(path):
        print("없는 파일을 부름: %s" % name)
        bad += 1
        continue
    text = open(path, encoding="utf-8").read()
    ready = 10 ** 9
    m = re.search(r"sys\.path\.(?:insert|append)|sys\.path\[", text)
    if m:
        ready = text.count("\n", 0, m.start()) + 1
    for node in ast.parse(text).body:
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("resources") and node.lineno < ready:
            print("경로를 잡기 전에 모듈을 부름: %s %d줄" % (name, node.lineno))
            bad += 1
            break
    # 함수 안에서 부르는 것, 이어서 부르는 모듈이 쓰는 것도 경로가 없으면 실패한다
    if not re.search(r"sys\.path\.insert\(0, (?:_ROOT|addon_root|root)\)", text):       # 다른 애드온의 폴더를 넣은 것은 소용없다
        who = needs_root(os.path.basename(name)[:-3])
        if who:
            print("경로를 잡지 않음: %s (%s 가 resources.lib 를 씀)" % (name, who))
            bad += 1
print("직접 실행되는 파일 %d개, 문제 %d" % (len(called), bad))
sys.exit(1 if bad else 0)

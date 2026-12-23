# -*- coding: utf-8 -*-
"""게시 전 검사: Kodi 가 직접 실행하는 파일(RunScript)이 모듈을 불러올 수 있는가.

직접 실행된 파일은 애드온 폴더를 모른다. 'from resources.lib import ...' 를 쓰려면 그 앞에서 sys.path 에 넣어야 한다.
빠뜨리면 그 버튼이 조용히 듣지 않는다 (R900: 재생 중 백 버튼).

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
    # 함수 안에서 부르는 것도 경로가 없으면 실패한다
    if ready == 10 ** 9 and "/" in name and re.search(r"^\s+from resources", text, re.M):
        print("경로를 잡지 않음 (함수 안에서 모듈을 부름): %s" % name)
        bad += 1
print("직접 실행되는 파일 %d개, 문제 %d" % (len(called), bad))
sys.exit(1 if bad else 0)

# -*- coding: utf-8 -*-
"""게시 전 검사: 우리 모듈에 없는 이름을 부르는 곳 (module.name). 실행해 봐야 터지는 오류를 미리 잡는다.

    python3 tools/check/attr_check.py <plugin.video.km 폴더>
"""
import ast
import glob
import os
import sys


def names(tree):
    out, star = {"__file__", "__name__", "__dict__", "__doc__"}, False
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef)):
            out.add(n.name)
        elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            out.add(n.id)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                star = star or a.name == "*"
                out.add((a.asname or a.name).split(".")[0])
        elif isinstance(n, ast.Global):
            out.update(n.names)
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "update" and "globals" in ast.dump(n.func):
            star = True
        elif isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Store) and "globals" in ast.dump(n.value):
            star = True
    return out, star


def main():
    lib = os.path.join(sys.argv[1], "resources", "lib")
    trees = {os.path.basename(p)[:-3]: ast.parse(open(p, encoding="utf-8").read()) for p in glob.glob(os.path.join(lib, "*.py"))}
    has = {k: names(t) for k, t in trees.items()}
    bad = set()
    for mod, tree in trees.items():
        alias, taken, set_on = {}, set(), set()
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom) and (n.module or "") == "resources.lib":
                for a in n.names:
                    if a.name in has:
                        alias.setdefault(a.asname or a.name, set()).add(a.name)
                    else:
                        taken.add(a.asname or a.name)
                        if not os.path.isdir(os.path.join(lib, a.name)):
                            bad.add((mod, n.lineno, "모듈 없음: " + a.name))
            elif isinstance(n, ast.ImportFrom) and (n.module or "").startswith("resources.lib."):
                src = n.module.split(".", 2)[2]
                if src in has and not has[src][1]:
                    for a in n.names:
                        if a.name != "*" and a.name not in has[src][0]:
                            bad.add((mod, n.lineno, "%s.%s" % (src, a.name)))
            elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                taken.add(n.id)
            elif isinstance(n, ast.arg):
                taken.add(n.arg)
            elif isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store) and isinstance(n.value, ast.Name):
                set_on.add((n.value.id, n.attr))
        if mod.startswith("plexkm_home_window_"):       # 홈 창의 나눠 둔 조각은 홈 창 본체의 이름을 쓴다
            for n in ast.walk(trees["plexkm_home_window"]):
                if isinstance(n, ast.ImportFrom) and (n.module or "") == "resources.lib":
                    for a in n.names:
                        if a.name in has:
                            alias.setdefault(a.asname or a.name, set()).add(a.name)
        for n in ast.walk(tree):
            if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in alias and n.value.id not in taken:
                if (n.value.id, n.attr) in set_on or any(has[m][1] or n.attr in has[m][0] for m in alias[n.value.id]):
                    continue
                bad.add((mod, n.lineno, "%s.%s" % ("/".join(sorted(alias[n.value.id])), n.attr)))
    for m, line, what in sorted(bad):
        print("실패 %s.py:%d %s" % (m, line, what))
    print("모듈에 없는 이름 %d개" % len(bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

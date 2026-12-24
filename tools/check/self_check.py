#!/usr/bin/env python3
"""self.이름() 으로 부르는데 그 클래스에도, 물려받은 클래스에도, 그 값을 넣는 곳도 없는 것을 찾는다.
함수를 지우고 부르는 곳을 남기면 그 버튼을 누를 때에야 오류가 난다 (R909: 재생 메뉴의 뒤로 키).
사용: python3 self_check.py <plugin 폴더>"""
import ast
import os
import sys

root = os.path.join(sys.argv[1], "resources", "lib")
CLASSES, FILES = {}, {}
for d, _s, fs in os.walk(root):
    if "vendor" in d:
        continue
    for f in fs:
        if f.endswith(".py"):
            p = os.path.join(d, f)
            FILES[p] = ast.parse(open(p, encoding="utf-8").read())
            for n in ast.walk(FILES[p]):
                if isinstance(n, ast.ClassDef):
                    CLASSES.setdefault(n.name, []).append(n)


def has(cls, seen=None):
    """(이 클래스가 아는 이름들, 밖에서 온 클래스를 물려받았나)"""
    seen = seen or set()
    out, open_ = set(), False
    for n in ast.walk(cls):
        if isinstance(n, (ast.FunctionDef, ast.ClassDef)):
            out.add(n.name)
        elif isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store):
            out.add(n.attr)
        elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            out.add(n.id)
    for b in cls.bases:
        nm = b.id if isinstance(b, ast.Name) else b.attr if isinstance(b, ast.Attribute) else ""
        if nm in ("object", "Exception"):
            continue
        if nm in CLASSES and nm not in seen:
            for c in CLASSES[nm]:
                o, x = has(c, seen | {nm})
                out |= o
                open_ = open_ or x
        elif not (nm.startswith("Window") or nm in ("Player", "Monitor", "Thread")):
            open_ = True
    return out, open_


# 다른 파일이 클래스나 객체에 나중에 붙이는 이름 (cls.이름 = ..., setattr)
LATE = set()
for t in FILES.values():
    for n in ast.walk(t):
        if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store):
            LATE.add(n.attr)
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.isidentifier():
            LATE.add(n.value)
        elif isinstance(n, ast.FunctionDef) and n.args.args and n.args.args[0].arg == "self":
            pass
KODI = set("""close show doModal getControl getFocus getFocusId setFocus setFocusId setProperty getProperty clearProperty clearProperties
addControl addControls removeControl removeControls getHeight getWidth getResolution setCoordinateResolution onInit onAction onClick onFocus
onDoubleClick onControl getListItem getListSize getCurrentListPosition setCurrentListPosition addItem addItems removeItem clearList
setContainerProperty setContent getCurrentContainerId abortRequested waitForAbort isPlaying isPlayingVideo isPlayingAudio getTime getTotalTime
getPlayingFile getVideoInfoTag seekTime stop pause play setSubtitles showSubtitles getAvailableSubtitleStreams setSubtitleStream
getAvailableAudioStreams setAudioStream start join is_alive isAlive run getName setName setDaemon isDaemon""".split())
SELF_MODULES = {n.name for t in FILES.values() for n in t.body if isinstance(n, ast.FunctionDef) and n.args.args and n.args.args[0].arg == "self"}
bad = 0
for p, t in sorted(FILES.items()):
    for c in ast.walk(t):
        if not isinstance(c, ast.ClassDef):
            continue
        know, _open = set(), False
        for same in CLASSES[c.name]:                # 홈 창처럼 여러 파일에 나눠 적은 클래스는 합쳐서 본다
            k, o = has(same)
            know, _open = know | k, _open or o
        if _open:
            continue
        inner = {id(x) for k in ast.walk(c) if isinstance(k, ast.ClassDef) and k is not c for x in ast.walk(k)}
        for n in ast.walk(c):
            if (id(n) not in inner and isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name)
                    and n.func.value.id == "self" and n.func.attr not in know and n.func.attr not in LATE
                    and n.func.attr not in KODI and n.func.attr not in SELF_MODULES):
                # 섞어 쓰는 클래스(Mixin): 이 클래스를 물려받는 쪽이 갖고 있으면 된다
                kids = [k for ks in CLASSES.values() for k in ks if any(getattr(b, "id", getattr(b, "attr", "")) == c.name for b in k.bases)]
                if any(n.func.attr in has(k)[0] for k in kids):
                    continue
                bad += 1
                print("%s:%d %s.%s 없음" % (os.path.basename(p), n.lineno, c.name, n.func.attr))
# 홈 창의 조각 파일은 함수만 홈 본체로 옮겨져 돈다. 조각에서 맨 위에 import 한 이름은 실행할 때 없다.
for p, t in sorted(FILES.items()):
    if os.path.basename(p).startswith("plexkm_home_window_"):
        for n in t.body:
            if isinstance(n, (ast.Import, ast.ImportFrom)) and getattr(n, "module", "") != "__future__":
                bad += 1
                print("%s:%d 맨 위 import 는 plexkm_home_window.py 에 두세요" % (os.path.basename(p), n.lineno))
# 창은 모두 포커스 안전 코드를 거쳐야 한다: 포커스를 잃은 채로는 리모컨이 아무것도 못 한다.
NO_FOCUS = {"_Hold", "SpeedHud", "TrickDialog", "PKMKodiExitCountdownDialogV2171", "PKMReturnFadeOverlayWindowV1505", "PKMUpdateProgressDialogV2169", "PlexKMHomeWindow"}       # 고를 것이 없는 화면
noguard = 0
for p, t in sorted(FILES.items()):
    src = open(p, encoding="utf-8").read()
    for c in ast.walk(t):
        if isinstance(c, ast.ClassDef) and c.name not in NO_FOCUS and any("WindowXML" in ast.dump(b) for b in c.bases):
            body = ast.get_source_segment(src, c) or ""
            if "guard_key" not in body and ".guarded(" not in body and "@guarded(" not in body and "ensure_focus" not in body:
                noguard += 1
                print("%s %s: 포커스 안전 코드가 없음 (@guarded 를 붙이세요)" % (os.path.basename(p), c.name))
bad += noguard
print("없는 self 함수 %d개" % bad)
sys.exit(1 if bad else 0)

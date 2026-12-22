"""우리 창에서 스킨이 읽는 이름 목록(pkm_own_names_r882.py)을 xml 에서 만든다. 인수 check 면 지금 파일과 같은지만 본다."""
import re,glob,sys
R='/home/claude/r877/plugin.video.km/resources/'
OUT=R+'lib/pkm_own_names_r882.py'
main=open(R+'skins/Default/1080i/plexkm_home_window.xml',encoding='utf-8').read()
own=set(m[1] for m in re.finditer(r'Window\.Property\(([^)]*)\)',main))
for f in [R+'skins/Default/1080i/plexkm_home_window.xml']+glob.glob('/tmp/skin304/xml/*.xml')+glob.glob(R+'lib/*.py')+glob.glob('/home/claude/dg/diag/*.py'):
    t=open(f,encoding='utf-8').read()
    own|=set(m[1] for m in re.finditer(r'Window\(1300\d\)\.Property\(([^)]*)\)',t))
    if f.endswith('.py'): own|=set(m[1] for m in re.finditer(r'(?<![\w)])Window\.Property\(([A-Za-z0-9_.]+)\)',t))
skin=set(m[1].strip() for t in [main] for m in re.finditer(r'(?:Set|Clear)Property\(([^,)]*)',t))|{'PlexKM.Sidebar.Expanded'}
own={k for k in own if k.startswith('PlexKM.') and '%' not in k and '$' not in k}; skin&=own
# 홈 창(10000)의 PlexKM.Info.* : 스킨 전체, 다른 인터프리터에서 도는 파이썬, 진단이 읽는 이름만
xml=[open(f,encoding='utf-8').read() for f in glob.glob(R+'skins/Default/1080i/*.xml')+glob.glob('/tmp/skin304/xml/*.xml')]
info=set()
for t in xml: info|=set(m[0] for m in re.finditer(r'PlexKM\.Info\.[A-Za-z0-9_.$\[\]-]+',t))
for f in glob.glob(R+'lib/*.py')+glob.glob(R+'../*.py')+glob.glob('/home/claude/dg/diag/*.py'):
    if '/plexkm_home_window' in f or f==OUT: continue
    t=open(f,encoding='utf-8').read()
    info|=set(m[0] for m in re.finditer(r'PlexKM\.Info\.[A-Za-z0-9_.%]+',t))
odd=sorted(k for k in info if '$' in k or '%' in k or '[' in k or k.endswith('.')); info={k for k in info if k not in odd}
assert odd==['PlexKM.Info.Cast%d.Name','PlexKM.Info.DisplayCast%d.Name','PlexKM.Info.DynamicBgBank%sColorV2140','PlexKM.Info.DynamicBgSideOpaqueColor.'],odd
info|={'PlexKM.Info.DisplayCast%d.Name'%i for i in range(25)}|{'PlexKM.Info.DynamicBgBank%sColorV2140'%b for b in 'AB'}      # 출연 이름은 DisplayCast 쪽을 먼저 읽는다
w=lambda s: ''.join('    "%s",\n'%k for k in sorted(s))
txt='''# -*- coding: utf-8 -*-
"""plexkm_home_window.xml 이 우리 창에서 읽는 이름들. tools/mknames.py 가 만든다. 손으로 고치지 않는다.
xml 에 Window.Property(...) 를 새로 쓰면 다시 만들어야 한다 (안 만들면 그 값은 화면에 나오지 않는다)."""
READ = frozenset((
%s))
# 스킨도 직접 쓰는 이름: 값이 같아 보여도 건너뛰지 않는다
SKIN_WRITES = frozenset((
%s))
# 홈 창의 PlexKM.Info.* 가운데 스킨이나 다른 인터프리터가 읽는 이름
INFO_READ = frozenset((
%s))
'''%(w(own),w(skin),w(info))
if 'check' in sys.argv: sys.exit(0 if open(OUT,encoding='utf-8').read()==txt else '이름 목록이 xml 과 다릅니다. mknames.py 를 돌리세요')
open(OUT,'w',encoding='utf-8').write(txt); print(len(own),len(skin),sorted(skin))

"""스킨 글꼴에 없는 글자를 다른 Noto 글꼴에서 가져와 더한다 (한글 글꼴의 모양·크기는 그대로)."""
import sys, unicodedata, glob
from fontTools.ttLib import TTFont
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.recordingPen import DecomposingRecordingPen
W,src,dst=sys.argv[1:4]
F=lambda fam:TTFont(glob.glob('/tmp/fnt/x/*%s-0*/package/*%s/NotoSans*_%s.ttf'%(fam,W,W))[0])
base=TTFont(src,recalcBBoxes=False); cm=base.getBestCmap(); box={a:getattr(base['head'],a) for a in('xMin','yMin','xMax','yMax')}; have=set(cm)
def add(font,want,forms=None):
    c=font.getBestCmap(); gs=font.getGlyphSet(); k=base['head'].unitsPerEm/font['head'].unitsPerEm; done={}
    n=0
    for cp in want:
        g=(forms or {}).get(cp) or c.get(cp)
        if cp in have or g is None: continue
        if g not in done:
            rec=DecomposingRecordingPen(gs); gs[g].draw(rec)
            pen=TTGlyphPen(None); rec.replay(TransformPen(pen,(k,0,0,k,0,0)))
            name='x.'+font['name'].getDebugName(1).replace(' ','')[:18]+'.'+g; gl=pen.glyph(); 
            base['glyf'][name]=gl; gl.recalcBounds(base['glyf'])
            base['hmtx'][name]=(round(gs[g].width*k), getattr(gl,'xMin',0) or 0); done[g]=name
            if 'vmtx' in base: base['vmtx'][name]=(base['head'].unitsPerEm,0)
        for t in base['cmap'].tables:
            if t.isUnicode() and (cp<0x10000 or t.format==12): t.cmap[cp]=done[g]
        have.add(cp); n+=1
    return n
ar=F('arabic'); ac=ar.getBestCmap()
# 이어 쓰는 모양(FB50-FDFF, FE70-FEFF): 글꼴에 직접 없으면 치환 표에서 찾는다
sub={}
G=ar['GSUB'].table
for fr in G.FeatureList.FeatureRecord:
    if fr.FeatureTag in('init','medi','fina','isol','rlig','liga'):
        for li in fr.Feature.LookupListIndex:
            for st in G.LookupList.Lookup[li].SubTable:
                st=getattr(st,'ExtSubTable',st)
                if hasattr(st,'mapping') and st.LookupType==1: sub.setdefault(fr.FeatureTag,{}).update(st.mapping)
                if hasattr(st,'ligatures'):
                    for a,L in st.ligatures.items():
                        for l in L: sub.setdefault('lig',{})[(a,)+tuple(l.Component)]=l.LigGlyph
forms={}; miss=[]
for cp in list(range(0xfb50,0xfe00))+list(range(0xfe70,0xff00)):
    if cp in ac: continue
    d=unicodedata.decomposition(chr(cp)).split()
    if not d or d[0] not in('<initial>','<medial>','<final>','<isolated>'): continue
    tag={'<initial>':'init','<medial>':'medi','<final>':'fina','<isolated>':'isol'}[d[0]]; b=[ac.get(int(x,16)) for x in d[1:]]
    if len(b)==1 and b[0]: forms[cp]=sub.get(tag,{}).get(b[0],b[0])
    else: miss.append(cp)
R=lambda *a:[x for p,q in a for x in range(p,q)]
print(W,'arabic',add(ar,R((0x600,0x700),(0x750,0x780),(0xfb50,0xfe00),(0xfe70,0xff00)),forms),'pres missing',len([m for m in miss if 0xfe70<=m]))
print('hebrew',add(F('hebrew'),R((0x590,0x600),(0xfb1d,0xfb50))))
print('thai',add(F('thai'),R((0xe00,0xe80))))
print('latin etc',add(F('noto-sans'),R((0xa0,0x250),(0x2b0,0x300),(0x370,0x530),(0x1e00,0x2000),(0x2000,0x2070),(0x20a0,0x20c0),(0x2100,0x2150))))
def enc(c):
    s=set()
    for a in range(0xa1,0xff):
        for b in range(0xa1,0xff):
            try: s.add(ord(bytes([a,b]).decode(c)))
            except Exception: pass
    return sorted(s)
print('jp',add(F('sans-jp'),enc('euc_jp')),'sc',add(F('sans-sc'),enc('gb2312')+enc('big5')))
base['maxp'].numGlyphs=len(base.getGlyphOrder()); base['maxp'].recalc(base); [setattr(base['head'],a,v) for a,v in box.items()]; base['post'].formatType=3.0
base.save(dst); c=TTFont(dst).getBestCmap(); import os; print(dst,len(c),os.path.getsize(dst))
print([hex(x) for x in map(ord,'محمد') if x not in c],[x for x in range(0xfe8d,0xfef5) if x not in c])

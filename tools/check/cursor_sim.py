"""실제와 같은 차례: 키·내부 신호가 한 줄로 서서 차례로 처리되고, 붙이기는 내부 신호 안에서 일어난다."""
import sys,random,importlib.util
def load(p):
    s=importlib.util.spec_from_file_location('c',p); m=importlib.util.module_from_spec(s); s.loader.exec_module(m); return m
C=load(sys.argv[1]); NOFIX=len(sys.argv)>3; N=int(sys.argv[2]) if len(sys.argv)>2 else 4000
clock=[0.0]; C._now=lambda: clock[0]
def sim(seed,unit=7,cold=False):
    R=random.Random(seed); now=100.0; clock[0]=now; cur=C.Cursor(); cur.cid=1; cur.cols=unit
    P=[]; t=101.0 if not cold else 100.0
    for _ in range(26): P.append(t); t+=R.choice([.12,.2,.27,.32])
    end=t+2.5; st={'pos':0,'size':60,'total':900}; q=[]; msgs=[]; run=None; ping=100.2; heavy=R.uniform(.5,1.5); lost=0
    frame=now
    while now<end:
        clock[0]=now
        if now>=frame:                          # Kodi 한 장: 키 먼저, 그다음 메시지
            frame=now+R.uniform(.016,.04)
            while P and P[0]<=now:
                P.pop(0)
                if st['pos']+unit<st['size']: st['pos']+=unit
                else: lost+=1
                q.append('key')
            for m in msgs:
                if m[0]=='bind': st['size']=m[1]; st['pos']=0
                else: st['pos']=min(m[1],st['size']-1)
            msgs=[]
        if now>=ping:
            q.append('ping'); ping=now+R.choice([.02,.05,.1,.2,.35])
        if run:
            if now>=run[0]:
                if run[1]: run[1]()
                cur.free_at=now; run=None
        elif q:
            k=q.pop(0); act=None; dur=R.choice([.005,.01,.015,.03])*heavy
            if k=='key':
                f=cur.key(1,unit,lambda:st['pos'])
            else:
                f=None if cur.synced else cur.idle(1,lambda:st['pos'])
                if R.random()<.35: dur=R.uniform(.05,.2)
                if st['pos']>=st['size']-6*unit and st['size']<st['total'] and R.random()<.4:
                    def act():
                        live=st['pos']; ns=st['size']+42; msgs.append(('bind',ns)); msgs.append(('sel',live)); cur.appended(1,live,ns,unit)
                    dur=R.uniform(.03,.3)
            if f is not None and not NOFIX: msgs.append(('sel',f))
            run=(now+dur,act)
        now+=R.uniform(.002,.006)
    return None if lost else (26*unit-st['pos'])//unit
M=N
for cold in (False,True):
    r=[x for x in (sim(s,7,cold) for s in range(M)) if x is not None]; N=len(r)
    print(sys.argv[1][-18:],'막 들어온 목록' if cold else '머물던 목록','어긋남 %.2f%%'%(100*sum(1 for x in r if x)/N),'모자람',sum(1 for x in r if x>0),'넘침',sum(1 for x in r if x<0),sorted(set(r)))

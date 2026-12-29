# 가짜 Plex 서버로 R965 설정 화면을 끝까지 돌린다. 진짜 서버, 토큰, 기기는 쓰지 않는다.
import sys,os,types,json,tempfile,threading,time
from unittest import mock
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
root=os.path.abspath(sys.argv[1]); sys.path.insert(0,root); D=tempfile.mkdtemp()
props={}; notes=[]; logs=[]; S={"plex_url":"","plex_token":"T1","plex_account_name":"나"}
class M(types.ModuleType):
    def __getattr__(s,n):
        if n.startswith("__"): raise AttributeError(n)
        return mock.MagicMock()
for n in ("xbmc","xbmcgui","xbmcaddon","xbmcvfs","xbmcplugin"): sys.modules[n]=M(n)
import xbmc,xbmcgui,xbmcaddon,xbmcvfs
xbmc.log=lambda t,*a,**k:logs.append(str(t)); xbmc.LOGINFO=1; xbmc.LOGWARNING=2; xbmc.LOGERROR=3; xbmc.LOGDEBUG=0; xbmc.sleep=lambda n:None
xbmc.getCondVisibility=lambda c:False; xbmcvfs.translatePath=lambda p:D+"/" if p.startswith("special://profile") else p
class Ad:
    def __init__(s,*a,**k):pass
    def getAddonInfo(s,k):return D
    def getSetting(s,k):return S.get(k,"")
    def setSetting(s,k,v):S[k]=v
xbmcaddon.Addon=Ad
class Win:
    def __init__(s,*a,**k):s._p=props
    def getProperty(s,k):return s._p.get(k,"")
    def setProperty(s,k,v):s._p[k]=v
    def clearProperty(s,k):s._p.pop(k,None)
class LI:
    def __init__(s,label="",*a,**k):s.l=label;s.l2="";s.p={}
    def setLabel(s,t):s.l=t
    def getLabel(s):return s.l
    def setLabel2(s,t):s.l2=t
    def setProperty(s,k,v):s.p[k]=v
    def getProperty(s,k):return s.p.get(k,"")
    def setArt(s,a):pass
class Lst:
    def __init__(s):s.i=[];s.at=0
    def reset(s):s.i=[];s.at=0
    def addItems(s,x):s.i+=x
    def size(s):return len(s.i)
    def getListItem(s,n):return s.i[n]
    def selectItem(s,n):s.at=n
    def getSelectedPosition(s):return s.at
class Dlg:
    def __init__(s,*a,**k):s._p={};s._c={};s.f=0;s.closed=False
    getProperty=lambda s,k:s._p.get(k,"")
    def setProperty(s,k,v):s._p[k]=v
    def clearProperty(s,k):s._p.pop(k,None)
    def getControl(s,i):return s._c.setdefault(i,Lst())
    def setFocusId(s,i):s.f=i
    def getFocusId(s):return s.f
    def close(s):s.closed=True
xbmcgui.Window=Win; xbmcgui.WindowXMLDialog=Dlg; xbmcgui.WindowXML=Dlg; xbmcgui.ListItem=LI
# ---- 가짜 서버
class Srv:
    def __init__(s,machine,name,libs,token):
        s.id,s.name,s.libs,s.token,s.up,s.asked=machine,name,libs,token,True,[]; s.deck=[]; s.gone=set()
        me=s
        class H(BaseHTTPRequestHandler):
            def log_message(s,*a):pass
            def do_GET(h):
                p=h.path.split("?")[0]; me.asked.append(p)
                if not me.up: h.connection.close(); return
                tok=h.headers.get("X-Plex-Token") or (h.path.split("X-Plex-Token=")+[""])[1].split("&")[0]
                if p!="/identity" and tok not in (me.token,)+tuple(getattr(me,'more',())): h.send_response(401); h.end_headers(); return
                if p in("/","/identity"): b='<MediaContainer machineIdentifier="%s" friendlyName="%s"/>'%(me.id,me.name)
                elif p=="/library/sections": b='<MediaContainer size="%d">%s</MediaContainer>'%(len(me.libs),"".join('<Directory key="%s" type="%s" title="%s"/>'%x for x in me.libs))
                elif p=="/library/onDeck": b="<MediaContainer>%s</MediaContainer>"%"".join('<Video ratingKey="%d" grandparentRatingKey="%d" librarySectionID="2" lastViewedAt="%d" viewOffset="5"/>'%x for x in me.deck)
                elif p.startswith("/library/metadata/"):
                    ks=p.split("/")[3].split(",")
                    if set(ks)&me.gone: h.send_response(404); h.end_headers(); return
                    b="<MediaContainer>%s</MediaContainer>"%"".join('<Video ratingKey="%s"/>'%k for k in ks)
                elif p.startswith("/status"): h.send_response(403); h.end_headers(); return
                else: b="<MediaContainer/>"
                b=b.encode(); h.send_response(200); h.send_header("Content-Length",str(len(b))); h.end_headers(); h.wfile.write(b)
        s.h=ThreadingHTTPServer(("127.0.0.1",0),H); s.url="http://127.0.0.1:%d"%s.h.server_port; threading.Thread(target=s.h.serve_forever,daemon=True).start()
A=Srv("AAA","집",[("1","movie","영화"),("2","show","드라마"),("3","movie","아이")],"T1")
B=Srv("BBB","가족",[("1","movie","영화"),("2","show","드라마"),("5","show","예능")],"T2")
C=Srv("CCC","친구",[("7","movie","옛날 영화")],"T3")
from resources.lib import pkm_plex_multi_r950 as mu, pkm_plex_names_r952 as nm, pkm_plex_add_r950 as ad, pkm_library_selection_flow as sel, pkm_settings_flow as sf, pkm_profile_r82 as pr, pkm_token_import as ti, pkm_dialog_r901 as dg
import urllib.request,xml.etree.ElementTree as ET
ad.PROBE_SEC=2; mu.EXTRA_WAIT=2
ACC={"P1":[A,B,C],"P2":[B],"P3":[C]}; WHO={"P1":"나","P2":"가족계정","P3":"친구계정"}
def plextv(url,token,**k):
    if "resources" in url: return json.dumps([{"provides":"server","clientIdentifier":x.id,"name":x.name,"accessToken":x.token,"connections":[{"uri":x.url,"local":False}]} for x in ACC[token]]).encode()
    return json.dumps({"title":WHO[token]}).encode()
pr._http=plextv; pr.plextv_token=lambda:"P1"; LINK=["P2"]; ti.link_account=lambda:LINK[0]
# ---- 사용자 고르기: 진짜 _select_home_user 에 가짜 plex.tv 와 가짜 창
HOME={"P1":[("11","나","1","0"),("12","아이","0","0"),("13","아내","0","1")],"P2":[("21","가족계정","1","0")],"P3":[("31","친구계정","1","0")]}
HOME["P1c"]=HOME["P1"]; ACC["P1c"]=[B]; WHO["P1c"]="아이"; ACC["P1w"]=[A,B,C]; WHO["P1w"]="아내"; B.more=("T2c",)
OF={"12":"P1c","13":"P1w","11":"P1"}; WHOPICK=[0]; asked=[]; SW=[]; PIN=["P1w"]
def xr(url,h,data=None,timeout=0):
    tk=h["X-Plex-Token"]
    if "/switch" in url: SW.append((tk,url.split("/users/")[1].split("/")[0])); return ET.fromstring('<user authenticationToken="%s"/>'%OF[SW[-1][1]])
    return ET.fromstring("<MediaContainer>%s</MediaContainer>"%"".join('<User id="%s" title="%s" admin="%s" protected="%s"/>'%u for u in HOME[tk]))
ti._xml_request=xr; ti._account_name=lambda t:WHO[t]; ti._prefetch_avatars_v229=lambda u:None
class UD:
    def __init__(s,*a,**k):s.u=k["users"]
    def doModal(s): asked.append([x["title"] for x in s.u]); s.result=WHOPICK[0]
ti.PKMPlexHomeUserDialog=UD; pr.login_pin_switch=lambda u,t:PIN[0]; ST={"user_id":"11"}; pr.load_state=lambda:dict(ST); RS=[]; pr.resync_watched=lambda c,mine=None:RS.append([x for x in("1",b2(1),b3(7)) if mine is None or mine(x)])
PICK=[None]; sf.open_pkm_list_dialog=lambda t,n,**k:PICK[0]; told=[]; dg.tell=lambda *a,**k:told.append(a); dg.ask=lambda *a,**k:True; SAID=[]; sf.open_pkm_confirm_dialog=lambda *a,**k:(SAID.append((a[0],)+((k["work"][0],)+tuple(k["work"][2](k["work"][1]())) if k.get("work") else ()))) or True; CH=[0]; ACCT=[0]; dg.choose=lambda t,o,**k:(ACCT[0] if t=="서버 추가" else (PICK[0] or [-1])[0] if t==ad.TITLE else CH[0]); WR=[""]; dg.write=lambda *a,**k:WR[0]
sf._notify=lambda m,*a,**k:notes.append(m)
# ---- 가짜 코어: 고른 라이브러리와 동기화만
class Core:
    st={"sel":["1","2"],"ok":True}; db=[]; synced=[]; result=1
    def clean_server_url(s):return S["plex_url"]
    def plex_token(s):return S["plex_token"]
    def plex_request_xml(s,path,*a,**k):
        one=lambda:ET.fromstring(urllib.request.urlopen(urllib.request.Request(A.url+path,headers={"X-Plex-Token":S["plex_token"]}),timeout=3).read())
        return mu.ask_all(path,"",one) if mu.everywhere(path) else one()
    def fetch_sections(s,refresh=True,selected_only=True,persist=True):
        if refresh: s.db[:]=[{"section_id":d.get("key"),"title":d.get("title"),"section_type":d.get("type")} for d in s.plex_request_xml("/library/sections")]
        return [dict(x) for x in s.db]
    def apply_section_order(s,x,save_merged=True):return list(x)
    def selected_sections_state(s):return list(s.st["sel"]),True
    def save_selected_sections(s,ids):
        old=s.st["sel"]; s.st["sel"]=list(dict.fromkeys(str(x) for x in ids)); return [x for x in s.st["sel"] if x not in old],[x for x in old if x not in s.st["sel"]]
    def load_local_section_meta_map(s):return {x["section_id"]:{} for x in s.db}
    def purge_sections_local_v2348(s,ids,reason=""):s.db[:]=[x for x in s.db if x["section_id"] not in ids]
    def initial_setup_completed(s):return s.st["ok"]
    def set_initial_setup_completed(s,v):s.st["ok"]=v
    def initial_sync_done(s):return s.st.get("done",True)
    def set_initial_sync_done(s,v):s.st["done"]=v
    def sync_all_sections(s,section_ids=None,**k):s.synced.append(list(section_ids)); s.st["done"]=bool(s.result); return s.result
    def env(s):return dict({n:getattr(s,n) for n in dir(s) if not n.startswith("_") and callable(getattr(s,n))},open_confirm=lambda *a,**k:True,progress_complete_and_wait=lambda *a,**k:False,prearm_sync_progress=lambda *a:None,signal_home_data_refresh=lambda **k:None,last_sync_failed_r461=lambda:[])
    def _library_selection_rows(s,live_required=False):return sel.library_selection_rows(s.env(),live_required)
    def _apply_library_selection(s,a,c,force=False,auth_initial=False):return sel.apply_library_selection(s.env(),a,c,force=force,auth_initial=auth_initial)
K=Core(); sf._core=lambda:K; sf._probe_candidate_plex_url_v1922=lambda u,timeout=3:A.up; sf._validate_saved_plex_endpoint_v1730=lambda *a,**k:True; sf._sync_runtime_plex_auth_settings_v1690=lambda m:True
sf._clear_plex_connection_state=lambda **k:None; sf._offline_or_server_switch_pending_v1382=lambda:bool(props.get("PlexKM.PlexOffline"))
from resources.lib import pkm_sources as ps; ps.has_plex=lambda:True; KODI=[False]; ps.has_kodi=lambda:KODI[0]; ps.kodi_sources=lambda:[]; ps.lib_pref=lambda s,k,d=None:d
from resources.lib import pkm_kodi_source as ks; ks.virtual_sections=lambda:[{"section_id":"k:movies","title":"내 영화","section_type":"movie"}]
from resources.lib import pkm_musicvideo as mv; mv.sources=lambda:[]
S["plex_url"]=A.url; nm._save(first={"id":"AAA","name":"집","url":A.url}); K.fetch_sections()
CLS=[v for v in vars(sf).values() if isinstance(v,type) and hasattr(v,"_show_server_r965")][0]
def new():
    d=CLS.__new__(CLS); Dlg.__init__(d)
    try: d.__init__()
    except Exception: pass
    d._list=d.getControl(d.LIST_ID); d._cat_list_r97=d.getControl(210); d._stack=[]; d._inline_address_active_v1711=False; d._payload=None; d._page=""; d._items=[]
    d._multiselect=False; d._preselect=set(); d._actionable=None; d._show_checks=set(); d._show_category_r97(1); return d
nmof=lambda x:x.p.get("server") or x.l; labels=lambda d:[nmof(x)+("|"+x.l2 if x.l2 else "") for x in d._list.i]; row=lambda d:nmof(d._list.i[d._list.at])
def go(d,text):
    n=[i for i,x in enumerate(d._list.i) if nmof(x).startswith(text)]; assert n,(text,labels(d)); d._list.at=n[0]; d._last_click_ms_v1382=0; d.onClick(d.LIST_ID)
def add(d,who):
    ACCT[0]=who
    go(d,"＋ 서버 추가")
def okk(d):d._last_click_ms_v1382=0; d.onClick(d.OK_ID)
checked=lambda d:[x.l for x in d._list.i if x.p.get("checked")=="1"]
b2=lambda n:str(2*10**15+n); b3=lambda n:str(3*10**15+n)
N=[0,0]
def ok(name,c,why=""):
    N[0 if c else 1]+=1; print("   " if c else "실패",name,"" if c else why)
def part(t): print(t)
def errs(): return [l for l in logs if "FAILED" in l and "Traceback" in l and "RESTART_MARKER" not in l]
def go_all():
    part("서버 한 대"); d=new(); L=labels(d)
    ok("서버 한 줄과 서버 추가, 나머지는 그대로",L[0]=="＋ 서버 추가" and L[1]=="현재 연결된 서버" and L[2]=="집|라이브러리 2개" and L[3]=="모든 서버에 공통" and len(L)==7,L)
    go(d,"집"); L=labels(d); ok("서버 화면: 옮기기, 빼기, 이름 없음",[x.split("|")[0] for x in L]==["라이브러리 선택","계정 인증","연결 상태","서버 주소"],L)
    go(d,"라이브러리 선택"); ok("제목과 고른 것",d.getProperty("PlexKM.Dialog.Title")=="라이브러리" and checked(d)==["영화","드라마"],checked(d)); d._back(); ok("뒤로: 라이브러리 줄",row(d)=="라이브러리 선택",row(d)); d._back(); ok("뒤로: 서버 줄",row(d)=="집",row(d))
    part("서버 추가 (다른 계정)"); PICK[0]=[0]; add(d,1)
    ok("바로 그 서버의 라이브러리만",d.getProperty("PlexKM.Dialog.Title")=="가족의 라이브러리" and [x.l for x in d._list.i]==["영화","드라마","예능"] and checked(d)==[],labels(d))
    go(d,"예능"); okk(d); ok("첫 서버의 선택 그대로",sorted(K.st["sel"])==sorted(["1","2",b2(5)]),K.st["sel"]); ok("새것만 동기화",K.synced[-1]==[b2(5)],K.synced)
    if d._page!="library_select": d=new(); go(d,"가족"); go(d,"라이브러리 선택")
    d._back(); ok("뒤로: 첫 화면의 새 서버 줄",row(d)=="가족",row(d)); go(d,"가족"); ok("그 서버 화면, 1개",d._page=="plex_server_r965" and "1개" in labels(d)[0] and d.getProperty("PlexKM.Dialog.Title")=="가족",labels(d)); ok("그 계정의 이름",any("가족계정" in x for x in labels(d)),labels(d)); d._back(); ok("뒤로: 가족 줄",row(d)=="가족",row(d))
    part("한 서버만 고르고 확인"); go(d,"집"); go(d,"라이브러리 선택"); go(d,"영화"); go(d,"아이"); okk(d); ok("다른 서버 그대로",sorted(K.st["sel"])==sorted(["2","3",b2(5)]),K.st["sel"])
    d=new(); go(d,"가족"); go(d,"라이브러리 선택"); go(d,"예능"); go(d,"영화"); okk(d); ok("반대쪽도 그대로",sorted(K.st["sel"])==sorted(["2","3",b2(1)]),K.st["sel"])
    d=new(); go(d,"가족"); go(d,"라이브러리 선택"); go(d,"영화"); okk(d); ok("모두 끄면 그 서버만 빈다",sorted(K.st["sel"])==["2","3"],K.st["sel"]); d=new(); go(d,"가족"); go(d,"라이브러리 선택"); go(d,"예능"); go(d,"드라마"); okk(d)
    part("이름, 차례"); d=new(); go(d,"가족"); WR[0]="거실"; go(d,"이름 바꾸기"); ok("이름 바꿈, 같은 줄",row(d)=="이름 바꾸기" and d.getProperty("PlexKM.Dialog.Title")=="거실",row(d)); go(d,"사이드메뉴 순서"); ok("옮긴 뒤 같은 줄",row(d)=="사이드메뉴 순서" and any("1번째 · 눌러서 아래로" in x for x in labels(d)),labels(d)); d._back(); ok("뒤로: 옮긴 자리의 그 서버",row(d)=="거실" and d._list.at==2,labels(d))
    go(d,"거실"); notes.clear(); go(d,"사이드메뉴 순서"); ok("맨 위에서는 아래로",notes and "아래로 내렸" in notes[0] and any("2번째 · 눌러서 위로" in x for x in labels(d)),(notes,labels(d))); go(d,"원래 이름으로"); ok("원래 이름",d.getProperty("PlexKM.Dialog.Title")=="가족"); d._back()
    part("서버가 꺼짐"); keep=list(K.st["sel"]); B.up=False; go(d,"가족"); notes.clear(); go(d,"연결 상태"); ok("답하지 않는다고 알림, 그 줄",notes and "답하지 않습니다" in notes[0] and "연결 안 됨" in labels(d)[2] and row(d)=="연결 상태",labels(d)); go(d,"라이브러리 선택"); ok("전에 받은 목록",len(d._list.i)==3 and len(checked(d))==2,labels(d)); d._back(); d._back(); go(d,"집"); go(d,"라이브러리 선택"); go(d,"영화"); okk(d); ok("꺼진 서버의 선택 그대로",sorted(K.st["sel"])==sorted(keep+["1"]),K.st["sel"])
    os.remove(D+"/"+mu.SECTIONS); d=new(); go(d,"집"); go(d,"라이브러리 선택"); go(d,"영화"); okk(d); ok("꺼졌고 목록도 없을 때 그대로",sorted(K.st["sel"])==sorted(keep),K.st["sel"])
    told.clear(); d=new(); go(d,"가족"); LINK[0]="P2"; go(d,"계정 인증"); ok("인증: 서버가 꺼짐",told and "답하지 않습니다" in told[0][1],told); B.up=True; told.clear(); LINK[0]="P3"; go(d,"계정 인증"); ok("인증: 그 계정에 없음",told and "서버가 없습니다" in told[0][1] and mu.find(2)["token"]=="T2",told); LINK[0]=""; told.clear(); go(d,"계정 인증"); ok("인증 그만둠: 조용히",not told)
    LINK[0]="P2"; go(d,"계정 인증"); ok("인증됨: 곧바로 연결됨",labels(d)[2].startswith("연결 상태|현재 연결됨"),labels(d)[2]); d._back(); K.fetch_sections()
    props["PlexKM.PlexOffline"]="1"; d=new(); ok("첫 서버가 꺼져도 둘째의 개수",any(x.startswith("가족|") and "2개" in x for x in labels(d)),labels(d)); props.pop("PlexKM.PlexOffline")
    part("빼기, 다시 더하기"); go(d,"가족"); go(d,"이 서버 빼기"); ok("뺀 뒤 서버 추가 줄",row(d)=="＋ 서버 추가" and len(labels(d))==7,labels(d)); ok("그 서버의 선택만 빠짐",sorted(K.st["sel"])==["2","3"],K.st["sel"])
    add(d,1); ok("전에 고른 것이 미리 골라짐",sorted(checked(d))==sorted(["드라마","예능"]),checked(d)); go(d,"예능"); okk(d); ok("예능 빼고 저장",sorted(K.st["sel"])==sorted(["2","3",b2(2)]),K.st["sel"])
    d=new(); go(d,"가족"); go(d,"계정 인증"); d._back(); go(d,"집"); go(d,"라이브러리 선택"); go(d,"영화"); okk(d); ok("다시 인증한 뒤 첫 서버만 고쳐도 끈 것이 살아나지 않음",sorted(K.st["sel"])==sorted(["1","2","3",b2(2)]),K.st["sel"])
    part("첫 서버 다시 인증"); before=[x for x in K.st["sel"] if len(x)>9]; ti.run_token_import=lambda:True; d=new(); go(d,"집"); go(d,"계정 인증"); ok("첫 서버의 라이브러리만",[x.l for x in d._list.i]==["영화","드라마","아이"],labels(d)); 
    ok("고른 것이 그대로 보임",checked(d)==["영화","드라마","아이"],checked(d))
    if d._page=="library_select": go(d,"드라마"); okk(d)
    ok("둘째 서버의 선택 그대로",[x for x in K.st["sel"] if len(x)>9]==before and "1" in K.st["sel"],K.st["sel"])
    part("둘을 한꺼번에"); d=new(); go(d,"가족"); go(d,"이 서버 빼기"); K.save_selected_sections(["1"]); nm._save(kept={}); PICK[0]=[0]; add(d,0); d=new(); add(d,0); d=new(); d._show_library_selection(push=True,gid=""); L=labels(d); ok("한 목록에 서버 이름을 붙여",len(L)==7 and any("친구" in x for x in L) and checked(d)==["영화 · 집"],L)
    go(d,"예능"); go(d,"옛날 영화"); okk(d); ok("고른 대로",sorted(K.st["sel"])==sorted(["1",b2(5),b3(7)]),K.st["sel"]); d._back(); ok("뒤로",d._page=="plex_connection",d._page); ok("세 줄과 서버 추가",[x.split("|")[0] for x in labels(d)][2:5]==["집","가족","친구"],labels(d))
    part("서버를 더할 때 사용자 고르기 (R966)")
    def drop_all():
        for n in("가족","친구"):
            d=new()
            if any(x.startswith(n) for x in labels(d)): go(d,n); go(d,"이 서버 빼기")
        asked.clear(); told.clear(); SW.clear(); return new()
    d=drop_all(); PICK[0]=[0]; WHOPICK[0]=0; add(d,0); ok("같은 계정: 물어봄, 본인이면 전환 없이",asked==[["나","아이","아내"]] and not SW and mu.find(2)["token"]=="T2",(asked,SW)); ok("다음은 그 서버의 라이브러리",d.getProperty("PlexKM.Dialog.Title")=="가족의 라이브러리",d.getProperty("PlexKM.Dialog.Title")); d._back(); go(d,"가족"); ok("고른 사용자의 이름",any("|나" in x or "나" in x.split("|")[-1] for x in labels(d) if x.startswith("계정 인증")),labels(d))
    d=drop_all(); WHOPICK[0]=1; add(d,0); ok("아이를 고름: 아이의 서버와 이름",SW==[("P1","12")] and nm.account("2")=="아이" and mu.find(2)["id"]=="BBB",(SW,nm.account("2"))); ok("첫 서버의 토큰은 그대로",S["plex_token"]=="T1",S["plex_token"])
    d=drop_all(); WHOPICK[0]=2; add(d,0); ok("비밀번호가 있는 사용자",nm.account("2")=="아내" and mu.find(2),nm.account("2"))
    d=drop_all(); PIN[0]=""; add(d,0); ok("비밀번호를 그만둠: 더하지 않고 조용히",not mu.servers() and not told,told); PIN[0]="P1w"
    WHOPICK[0]=None; add(d,0); ok("사용자 고르기를 그만둠",not mu.servers() and not told and d._page!="library_select",told)
    ST["user_id"]="12"; pr.plextv_token=lambda:"P1c"; WHOPICK[0]=0; SW.clear(); add(d,0); ok("아이 프로필에서 관리자를 고름: 전환함",SW==[("P1c","11")] and nm.account("2")=="나",(SW,nm.account("2")))
    d=drop_all(); WHOPICK[0]=1; add(d,0); ok("아이 프로필에서 아이: 전환 없이",not SW and nm.account("2")=="아이",(SW,nm.account("2"))); ST["user_id"]="11"; pr.plextv_token=lambda:"P1"
    d=new(); go(d,"가족"); RS.clear(); LINK[0]="P1"; go(d,"계정 인증"); ok("다시 인증, 같은 사용자: 기록은 그대로",not RS and nm.account("2")=="아이",(RS,nm.account("2"))); WHOPICK[0]=0; go(d,"계정 인증"); ok("다른 사용자: 그 서버의 기록만 새로",RS==[[b2(1)]] and nm.account("2")=="나",(RS,nm.account("2")))
    d=drop_all(); WHOPICK[0]=0; LINK[0]="P2"; add(d,1); ok("다른 계정: 연결 다음에 물어봄",asked==[["가족계정"]] and nm.account("2")=="가족계정",asked)
    d=drop_all(); PICK[0]=[0]; add(d,0); d=new(); add(d,0); d=new()
    C.up=False; mu.is_down(3); 
    try: mu.xml(3,"/library/sections")
    except Exception: pass
    go(d,"친구"); go(d,"이 서버 빼기"); C.up=True; ok("뺀 자리의 끊김 표시도 지움",not mu.is_down(3))
    part("동기화, 이어보기"); from resources.lib import pkm_plex_client as pc, pkm_own_watch_r895 as ow, pkm_sync as sy, pkm_file_warm_r873 as fw
    rk=lambda x:[n.get("ratingKey") for n in x]; ask=lambda p:pc.plex_request_xml(p,timeout=3)
    pc.clean_server_url=lambda env=None:A.url; pc.plex_token=lambda env=None:"T1"; pc._r50_lan_route=lambda u,env=None:u
    A.deck=[(11,10,100),(12,10,300)]; B.deck=[(11,10,200)]; ok("두 서버를 본 순서로",rk(ask("/library/onDeck"))==["12",b2(11),"11"],rk(ask("/library/onDeck")))
    ow._load()["items"][b2(11)]=[int(time.time()),1,0,b2(10),"",0]; ow.set_receive_only(True); pc._REQUEST_CACHE_V1937.clear(); ok("받기만: 둘째 서버에서 다 본 것도 빠짐",b2(11) not in rk(ask("/library/onDeck")),rk(ask("/library/onDeck"))); ow._mem["items"].clear(); ow.set_receive_only(False)
    try: ask("/status/sessions/history/all")
    except Exception: pass
    ok("주인만 보는 기록을 거절해도 끊긴 것이 아님",not mu.is_down(2))
    ok("섞어 물음",rk(ask("/library/metadata/5,"+b2(6)))==["5",b2(6)]); B.gone={"6"}; msg=""
    try: ask("/library/metadata/5,"+b2(6))
    except Exception as x: msg=str(x)
    ok("지워진 번호면 한 편씩 묻게 알림","HTTP error 4" in msg,msg); B.gone=set(); B.up=False
    try: got=rk(ask("/library/metadata/5,"+b2(6)))
    except Exception as x: got=str(x)
    ok("한 서버가 꺼져도 나머지는 답",got==["5"],got); pc._REQUEST_CACHE_V1937.clear(); ask("/library/onDeck"); ok("답하지 않은 서버를 안다",getattr(mu,"quiet_deck",lambda:0)()=={2})
    gone=[]; sy._ENV=getattr(sy,"_ENV",{}); sy._bind_env=lambda e:None; sy._ENV["purge_sections_local_v2348"]=lambda ids,reason="":gone.extend(ids) or {}; sy.log=lambda *a,**k:None
    sy._startup_purge_removed_plex_sections_v2348([{"section_id":"1"}],["1","2",b2(5)]); ok("답 없는 서버의 라이브러리는 지우지 않음",gone==["2"],gone)
    ok("파일의 서버를 봄",not fw._alive("/library/parts/"+b2(9)+"/1/f.mkv") if fw._alive.__code__.co_argcount else False); B.up=True
    part("첫 서버의 주소를 바꿈"); K.load_state=lambda:{"selected_sections":["1",b2(5)],"section_order":["1",b2(5)]}; box={}; K.save_state=box.update; sf._reset_selection_for_server_sections_v1310(K,[{"section_id":x} for x in "789"]); ok("둘째 서버의 선택은 남음",box["selected_sections"]==["7","8","9",b2(5)] and box["section_order"][-1]==b2(5),box.get("selected_sections"))
    part("처음 설치할 때 두 대"); K.st.update(ok=False,sel=[]); d=new(); ok("설정 중에는 예전 줄",[x.split("|")[0] for x in labels(d)][0]=="계정 인증",labels(d)); d._handle_plex_r952("login"); ok("두 서버를 한 목록에",len(d._list.i)==6,labels(d)); K.st["ok"]=True
def lib():
    part("라이브러리 관리 (R969)"); K.st["ok"]=True; K.save_selected_sections(["1","2",b2(5)]); ps.is_section_hidden=lambda s:False; ps.lib_pref=lambda s,k,d=None:d
    from resources.lib import pkm_scan_queue_r465 as sq; sq.pending=lambda:[]
    for x in list(mu.servers()):
        if x["slot"]!=2: mu.remove(x["slot"])
    if not mu.servers(): PICK[0]=[0]; WHOPICK[0]=0; add(new(),0)
    K.save_selected_sections(["1","2",b2(5)]); K.fetch_sections(); d=new(); d._show_category_r97(0); L=labels(d); T=lambda:d.getProperty("PlexKM.Dialog.Title")
    ok("서버를 먼저",[x.split("|")[0] for x in L]==["＋ 라이브러리 추가","서버","집","가족"],L)
    ok("작은 제목은 누를 수 없음",[x.p.get("head") for x in d._list.i][1]=="1" and d._list.i[1].p["actionable"]=="0")
    go(d,"가족"); L=labels(d); ok("그 서버의 것만",T()=="가족의 라이브러리" and [x.split("|")[0] for x in L]==["라이브러리 선택","예능","이 서버만 새로 고침","이 서버를 처음부터 다시 받기"],L)
    go(d,"예능"); ok("라이브러리 하나",d._page=="library_detail_r335",d._page); d._back(); ok("뒤로: 그 서버",T()=="가족의 라이브러리",T())
    d._lib_rerender_r335(b2(5),1,0); d._back(); ok("고친 뒤 뒤로: 그 서버",T()=="가족의 라이브러리",T()); d._back(); ok("다시 뒤로: 첫 화면의 그 줄",T()=="라이브러리 관리" and row(d)=="가족",(T(),row(d)))
    go(d,"가족"); go(d,"라이브러리 선택"); ok("그 서버에서 고르기",[x.l for x in d._list.i]==["영화","드라마","예능"] and checked(d)==["예능"],labels(d)); go(d,"영화"); okk(d); ok("다른 서버 그대로",sorted(K.st["sel"])==sorted(["1","2",b2(1),b2(5)]),K.st["sel"])
    d=new(); d._show_category_r97(0); got=[]; d._lib_refresh_r335=lambda e,full=False:got.append(sorted(x["sid"] for x in e)); go(d,"집"); go(d,"이 서버만 새로 고침"); ok("그 서버만 새로 고침",got==[["1","2"]],got); d._back(); d._show_category_r97(6); ask=[]; M=sys.modules[type(d).__module__]; old=M.open_pkm_confirm_dialog; M.open_pkm_confirm_dialog=lambda *a,**k:ask.append(a[0]) or True
    go(d,"라이브러리 다시 받기"); ok("초기화에서 처음부터 다시 받기",ask==["처음부터 다시 받을까요?"] and len(got[-1])==4,(ask,got))
    hit=[]; [setattr(d,n,lambda n=n:hit.append(n)) for n in ("_clear_screen_cache_flow_r926","_r97_reset_plex_connection_flow","_run_full_reset_v1997")]; d._show_category_r97(6)
    ok("초기화는 네 줄",[x.split("|")[0] for x in labels(d)]==["화면 캐시 비우기","라이브러리 다시 받기","Plex 연결 초기화","전체 초기화"],labels(d))
    for w in ("화면 캐시","Plex 연결","전체 초기화"): go(d,w)
    ok("초기화 줄마다 맞는 일",hit==["_clear_screen_cache_flow_r926","_r97_reset_plex_connection_flow","_run_full_reset_v1997"],hit); ok("빨간 줄",[x.p.get("danger") for x in d._list.i]==["0","0","1","1"],[x.p.get("danger") for x in d._list.i])
    from resources.lib import pkm_taste_rows_r473 as tr; tr.clear_picks=lambda:hit.append("clear"); d._show_category_r97(2); go(d,"취향 모두 지우기"); ok("취향 모두 지우기",hit[-1]=="clear",hit); u=S["plex_url"]; tk=S["plex_token"]; S["plex_url"]=S["plex_token"]=""; d._show_category_r97(6); ok("Plex 없으면 두 줄",len(labels(d))==2,labels(d)); S["plex_url"]=u; S["plex_token"]=tk
    M.open_pkm_confirm_dialog=old; d=new(); d._show_category_r97(0)
    go(d,"＋ 라이브러리 추가"); L=labels(d); ok("어느 서버에서 더할지",L[0].startswith("집|") and L[1].startswith("가족|") and L[2].startswith("이 기기"),L); go(d,"가족"); ok("그 서버의 선택 화면",T()=="가족의 라이브러리" and d._page=="library_select",T())
    X={"sel":["1"],"done":True}; said=[]; prog=[]
    def save(x): o=X["sel"]; X["sel"]=list(x); return [i for i in x if i not in o],[i for i in o if i not in x]
    E={"selected_sections_state":lambda:(X["sel"],True),"initial_sync_done":lambda:X["done"],"set_initial_sync_done":lambda v=True:X.update(done=v),"save_selected_sections":save,
       "open_confirm":lambda *a,**k:said.append(a) or (k["yes_prepare"]() if "yes_prepare" in k else True),"prearm_sync_progress":lambda *a:prog.append(a) or 1,"sync_all_sections":lambda **k:prog.append(k["progress_title"]) and False,"signal_home_data_refresh":lambda **k:None}; [E.setdefault(n,lambda *a,**k:None) for n in ("prune_removed_sections","open_message","log","notify")]
    sel.apply_library_selection(E,[{"section_id":"1","title":"영화"},{"section_id":b2(5),"title":"예능"}],[0,1]); ok("싱크 창에 서버 이름",said and said[0][:2]==("가족 라이브러리 싱크","선택한 라이브러리 1개를 싱크합니다\n계속할까요?") and prog[0][0]==prog[1]=="가족 라이브러리 싱크",(said,prog)); ok("그만두면 전 상태로",X=={"sel":["1"],"done":True},X)
    d=new(); d._show_category_r97(1); go(d,"가족"); go(d,"라이브러리 선택"); n=[]; old=d._list.selectItem; d._list.selectItem=lambda i:(n.append(i),old(i)); d._back(); d._back(); ok("뒤로: 막대가 바로 그 서버에, 한 번씩만",row(d)=="가족" and len(n)==2,(row(d),n))
    d=new(); d._show_category_r97(0); go(d,"가족"); n=[]; old2=d._list.selectItem; d._list.selectItem=lambda i:(n.append(i),old2(i)); d._back(); ok("라이브러리 관리도",row(d)=="가족" and len(n)==1,(row(d),n))
    KODI[0]=True; d=new(); d._show_category_r97(0); L=labels(d); ok("이 기기도 한 줄",any(x.startswith("내 저장소|") for x in L),L); go(d,"내 저장소"); ok("이 기기의 것만",any(x.startswith("내 영화") for x in labels(d)) and not any("영화|" in x and "집" in x for x in labels(d)),labels(d)); KODI[0]=False
    d=new(); d._show_category_r97(0); go(d,"가족"); ok("라이브러리 관리에는 빼기 없음",not any("빼기" in x for x in labels(d)),labels(d))
    d=new(); d._show_category_r97(1); ok("서버마다 점",[x.p.get("live") for x in d._list.i if x.p.get("server")]==["on","on"],[x.p.get("live") for x in d._list.i])
    go(d,"집"); ok("첫 서버에는 빼기 없음",not any("빼기" in x for x in labels(d)),labels(d)); d._back(); go(d,"가족"); ok("빼기는 빨간 줄",[x.p.get("danger") for x in d._list.i if "빼기" in x.l]==["1"]); d._back()
    import time as _t; [_t.sleep(.1) for _ in range(60) if d._live_busy_r975]; B.up=False; d._live_check_r975(); _t.sleep(2); ok("꺼지면 빨간 점과 글",[x.p.get("live") for x in d._list.i if x.p.get("server")][1]=="off" and "연결 안 됨" in [x for x in labels(d) if "라이브러리" in x][1],(labels(d),[x.p.get("live") for x in d._list.i])); B.up=True; d._live_check_r975(); _t.sleep(1.5); ok("다시 켜지면 초록",[x.p.get("live") for x in d._list.i if x.p.get("server")][1]=="on",[x.p.get("live") for x in d._list.i]); d=new()
    go(d,"가족"); go(d,"이 서버 빼기"); ok("묻고, 하는 중, 뺐다고 알림",SAID[-1][:3]==("가족 서버를 뺄까요?","가족 서버를 빼는 중입니다","가족 서버를 뺐습니다"),SAID[-1])
    PICK[0]=[0]; WHOPICK[0]=0; add(new(),0); A=lambda n:type("A",(),{"getId":lambda s:n,"getButtonCode":lambda s:0})()
    d=new(); d._show_category_r97(1); go(d,"가족"); C1=d.CATEGORY_ID_R97; was=[]; d.close=lambda:was.append(1); d.getFocusId=lambda:C1; d.onAction(A(92)); ok("왼쪽 메뉴에서 뒤로: 한 단계",not was and d._page=="plex_connection" and row(d)=="가족",(was,d._page)); d.onAction(A(92)); ok("첫 화면에서만 닫힘",was==[1],was); mu.remove(2)
    K.save_selected_sections(["1","2"]); d=new(); d._show_category_r97(0); L=labels(d); ok("서버 한 대: 바로 목록",[x.split("|")[0] for x in L]==["＋ 라이브러리 추가","영화","드라마","새로 고침"],L)
try: go_all(); lib()
except Exception as x:
    import traceback; N[1]+=1; print('멈춤',''.join(traceback.format_exc())[-900:])
e=errs(); ok("숨은 오류 없음",not e,"\n".join(x[-600:] for x in e[:3]))
print("통과 %d, 실패 %d"%tuple(N))

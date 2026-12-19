import sqlite3, re, json, collections
r = sqlite3.connect("final.db"); m = sqlite3.connect("file:/tmp/actor/actor_ko_master.db?mode=ro", uri=True)
norm = lambda s: re.sub(r"[\s\-·・.,'‧]", "", s or "")
cw = lambda x: re.sub(r"\s*\(.*\)$", "", x or "").strip().rstrip(".")
wiki = {p: (l, w) for p, l, w in r.execute("select tmdb_id,label,kowiki from wiki")}
aka = {p: json.loads(a) for p, a in r.execute("select tmdb_id,names from aka")}
g = {p: cw(k) for p, k in r.execute("select tmdb_id,ko from names where model='gemma3:12b'")}
t = {p: cw(k) for p, k in r.execute("select tmdb_id,ko from names where model='translategemma:12b'")}
def broken(ko):
    return (not ko or not re.search("[가-힣]", ko) or "," in ko or re.search(r"[가-힣][A-Za-z]|[A-Za-z][가-힣]", ko)
            or re.search(r"[^\sA-Za-z가-힣\-·.'&]", ko) is not None or re.search(r"[가-힣]-[가-힣]", ko) is not None and len(ko) <= 5)
def korean(pob, on, d):
    b = (pob or "") + " " + (d.get("birth", "") if isinstance(d, dict) else "")
    return bool(re.search(r"Korea|대한민국|서울|Seoul|Busan|부산|한국", b)) or bool(re.search("[가-힣]", on or ""))
def good(x): return x and re.search("[가-힣]", x) and not broken(x)
decide = {}
for pid, on, ko, src, pob in m.execute("select tmdb_id, original_name, korean_name, source_name, place_of_birth from actors"):
    d = aka.get(pid, {}); al = d.get("aka", []) if isinstance(d, dict) else d
    wl, kw = wiki.get(pid, ("", ""))
    ev = [x for x in (cw(kw), cw(wl)) if good(x)]
    src_h = src if src and re.search("[가-힣]", src) and good(src) else ""
    known = {norm(x) for x in ev + [x for x in al if re.search("[가-힣]", x)] + ([src_h] if src_h else [])}
    if norm(ko) in known:
        decide[pid] = ("유지:근거 일치", ko); continue
    if korean(pob, on, d):
        if broken(ko):
            new = src_h or (ev[0] if ev else "") or g.get(pid, "")
            decide[pid] = ("한국 배우:깨진 이름 교체", new if good(new) else ko)
        else:
            decide[pid] = ("한국 배우:유지", ko)
        continue
    if ev:
        decide[pid] = ("위키로 교체", ev[0]); continue
    gg, tt = g.get(pid, ""), t.get(pid, "")
    if norm(gg) == norm(ko) or norm(tt) == norm(ko):
        decide[pid] = ("유지:모델 동의", ko); continue
    if good(gg) and norm(gg) == norm(tt):
        decide[pid] = ("두 모델 일치로 교체", gg); continue
    if broken(ko):
        if good(gg) and norm(gg) == norm(tt):
            decide[pid] = ("깨진 이름 교체", gg); continue
        mm = re.search(r"[\(/]\s*([^\)/]+)\)?\s*$", ko)
        stripped = (mm.group(1) if mm else ko).strip()
        if good(stripped):
            decide[pid] = ("깨진 이름 교체", stripped); continue
        if good(gg):
            decide[pid] = ("깨진 이름 교체", gg); continue
    decide[pid] = ("유지:판단 불가", ko)

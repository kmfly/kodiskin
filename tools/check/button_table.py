"""스킨과 창 파일에서 포커스를 받을 수 있는 모든 컨트롤과 그 표시 조건(부모까지)을 뽑는다. 진단 프로그램의 '버튼 동작'이 쓴다.
python3 button_table.py <plugin 폴더> <skin xml 폴더> <낼 json>"""
import glob, json, os, sys, xml.etree.ElementTree as ET
KIND = {"button", "radiobutton", "togglebutton", "list", "fixedlist", "panel", "wraplist", "slider", "edit"}
plug, skin, out = sys.argv[1:4]
inc = {}
for f in glob.glob(skin + "/*.xml"):
    try:
        for i in ET.parse(f).getroot().iter("include"):
            if i.get("name"):
                inc[i.get("name")] = i
    except ET.ParseError:
        pass


def num(n, tag):
    try:
        return float((n.findtext(tag) or "").strip())
    except ValueError:
        return None


def walk(node, conds, got, deep=0):
    for c in node:
        if c.tag == "include" and deep < 12:
            name = (c.get("content") or (c.text or "")).strip()
            more = [c.get("condition")] if c.get("condition") else []
            if name in inc:
                d = inc[name].find("definition")
                walk(d if d is not None else inc[name], conds + more, got, deep + 1)
            continue
        if c.tag == "control":
            v = [" ".join((x.text or "").split()) for x in c.findall("visible") if (x.text or "").strip()]
            here = conds + v
            t, i = c.get("type"), c.get("id") or ""
            if t in KIND and i.isdigit():
                w, h = num(c, "width"), num(c, "height")
                tiny = (w is not None and w <= 2) or (h is not None and h <= 2)
                got.setdefault(int(i), {"t": t, "c": [x for x in here if "$PARAM" not in x and x.lower() != "true"],
                                        "tiny": tiny, "en": [" ".join((x.text or "").split()) for x in c.findall("enable")],
                                        "click": len(c.findall("onclick"))})
            walk(c, here, got, deep)
        elif c.tag in ("controls", "definition"):
            walk(c, conds, got, deep)


table = {}
for f in sorted(glob.glob(plug + "/resources/skins/Default/1080i/*.xml")) + [skin + "/" + x for x in ("VideoOSD.xml", "Custom_1113_PKMRate.xml", "Custom_1198_PKMPlaybackOptions.xml", "Custom_1197_PKMFullPlot.xml", "Custom_1115_PKMPlayTour.xml")]:
    got = {}
    walk(ET.parse(f).getroot(), [], got)
    if got:
        table[os.path.basename(f)] = got
json.dump(table, open(out, "w"), ensure_ascii=False, indent=0)
print({k: len(v) for k, v in table.items()})

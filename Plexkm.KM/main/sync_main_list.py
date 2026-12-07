# -*- coding: utf-8 -*-
"""R650: KM 저장소에 보이는 PlexKM 목록(main/addon_list.xml)은 설치 도우미와 KM 저장소만 담는다.
전체 목록(../addon_list.xml, PlexKM 구성 저장소용)을 게시한 뒤 이 파일을 실행하면
두 항목을 전체 목록에서 그대로 복사하고 md5 를 다시 만든다.

    cd Plexkm.KM\\main
    python sync_main_list.py
"""
import hashlib
import io
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
FULL = os.path.join(HERE, "..", "addon_list.xml")
MAIN = os.path.join(HERE, "addon_list.xml")
KEEP = ("script.pkm.setup", "repository.km")

s = io.open(FULL, "r", encoding="utf-8").read()
head = s[:s.index("<addons>") + len("<addons>")]
blocks = []
for aid in KEEP:
    m = re.search(r'<addon id="%s".*?</addon>' % re.escape(aid), s, re.S)
    if not m:
        raise SystemExit("not in full list: " + aid)
    blocks.append(m.group(0))
out = head + "\n" + "\n".join(blocks) + "\n</addons>\n"
io.open(MAIN, "w", encoding="utf-8", newline="\n").write(out)
md5 = hashlib.md5(out.encode("utf-8")).hexdigest()
io.open(MAIN + ".md5", "w", encoding="utf-8").write(md5)
print("main list:", re.findall(r'<addon id="([^"]+)"[^>]*version="([^"]+)"', out), md5)

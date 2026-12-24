# -*- coding: utf-8 -*-
"""게시 전 검사: 새 기기가 저장소에서 설치할 수 있는가.

목록(addon_list.xml)에 적힌 버전의 zip 이 실제로 있고, zip 안의 버전이 같고, md5 가 맞고,
PlexKM 끼리 필요한 버전이 채워지는지 본다. KM 저장소에 보이는 마법사 목록(Plexkm.KM/main)도 함께 맞춘다.
12-25 에 마법사 목록이 옛 버전을 가리킨 채 그 zip 을 지워 새 기기 설치가 실패했다.

    python3 tools/check/repo_check.py [저장소 폴더]
"""
import hashlib
import os
import subprocess
import sys
import xml.etree.ElementTree as E
import zipfile

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", ".."))
LISTS = (("Plexkm.KM/main/addon_list.xml", "Plexkm.KM/zip"), ("Plexkm.KM/addon_list.xml", "Plexkm.KM/zip"),
         ("Destiny.KM/addon_list.xml", "Destiny.KM/zip"), ("Estuary.KM/addon_list.xml", "Estuary.KM/zip"))
num = lambda v: [int(x) if x.isdigit() else 0 for x in (v or "0").split(".")]


def main():
    subprocess.check_call([sys.executable, os.path.join(ROOT, "Plexkm.KM/main/sync_main_list.py")], stdout=subprocess.DEVNULL)
    bad, seen = [], {}
    for lst, zips in LISTS:
        path = os.path.join(ROOT, lst)
        if hashlib.md5(open(path, "rb").read()).hexdigest() != open(path + ".md5").read().strip()[:32]:
            bad.append("%s: md5 가 다름" % lst)
        for a in E.parse(path).getroot():
            aid, ver = a.get("id"), a.get("version")
            seen[aid] = max(seen.get(aid, "0"), ver, key=num)
            z = os.path.join(ROOT, zips, aid, "%s-%s.zip" % (aid, ver))
            if not os.path.exists(z):
                bad.append("%s: %s %s 의 zip 이 없음 (새 기기에서 설치 실패)" % (lst, aid, ver))
                continue
            f = zipfile.ZipFile(z)
            inside = E.fromstring(f.read(next(n for n in f.namelist() if n.count("/") == 1 and n.endswith("/addon.xml"))))
            if inside.get("version") != ver:
                bad.append("%s: %s 목록은 %s, zip 안은 %s" % (lst, aid, ver, inside.get("version")))
    for a in E.parse(os.path.join(ROOT, "Plexkm.KM/addon_list.xml")).getroot():
        for i in a.iter("import"):
            need = i.get("addon")
            if need in seen and num(seen[need]) < num(i.get("version")):
                bad.append("%s 가 %s %s 을 요구하는데 저장소에는 %s" % (a.get("id"), need, i.get("version"), seen[need]))
    print("\n".join(bad) if bad else "저장소 목록과 파일 문제 0")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

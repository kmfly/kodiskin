# -*- coding: utf-8 -*-
"""게시 전에 돌리는 검사: 공통 모듈을 거치지 않는 코드가 생겼는지 본다.

    python3 tools/check/rule_check.py <plugin.video.km 폴더> [--save]

rules.json 의 'left' 는 아직 옮기지 못한 옛 자리의 개수다. 늘어나면 실패, 줄어들면 --save 로 다시 적는다.
"""
import glob
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RULES = [
    # 이름, 무엇을 하는 코드인가, 찾을 글, 그 일을 맡은 공통 모듈
    ("spinner", "재생 멈춤 스피너 켜기·끄기", r'(?:set|clear)Property\("PlexKM\.Play\.Frozen\.R893"', ["pkm_frozen_spinner_r893"]),
    ("seek", "재생 위치 옮기기", r'\.seekTime\(', ["pkm_seek_quick"]),
    ("arrive", "옮긴 장면이 나왔는지 판단", r'Player\.Seeking', ["pkm_seek_quick", "pkm_frozen_spinner_r893", "pkm_moved_r911", "pkm_live_sub_r930"]),
    ("watch", "시청 기록 보내기", r'plex_request\(\s*"/:/(?:timeline|scrobble|unscrobble|progress)', ["pkm_playback"]),
    ("tmdb", "TMDB 에 묻기", r'plugin://plugin\.video\.themoviedb\.helper', ["pkm_tmdb_r898"]),
    ("return", "재생 뒤 돌아갈 화면", r'"PlexKM\.Playback\.ReturnInline\.', ["pkm_return_state_r896", "pkm_focus_audit"]),
    ("plex", "Plex 에 직접 접속", r'"X-Plex-Token"\s*:|X-Plex-Token=', ["pkm_plex_client", "pkm_plex_multi_r950", "pkm_picture_r900", "pkm_token_import", "pkm_profile_r82", "pkm_live_sub_r930"]),      # live_sub: 직접 접속하지 않고 자막 서버에 건넨다
    ("bar", "이어보기 진행바", r'PlexKM\.ResumeBar|resume_composite|ResumeProgressComposite', ["pkm_poster_bar_r899"]),
    ("dialog", "Kodi 순정 창·알림", r'xbmcgui\.Dialog\(\)|DialogProgress|\bNotification\(', ["pkm_dialog_r901", "pkm_notify"]),
    ("db", "DB 직접 열기", r"\bsqlite3\.connect\(", ["pkm_ro_db_r882", "pkm_db_r909", "pkm_perf_extra_r270"]),
    ("texture", "Kodi 그림 저장소 확인", r'Textures13|Textures\.GetTextures', ["pkm_texture_r900", "pkm_perf_extra_r270"]),
    ("play", "영상 재생 시작", r'executebuiltin\(\s*[\'"]PlayMedia|Player\(\)\.play\(|\b(?:pl|p|player|_player)\.play\(', ["pkm_play_start_r903"]),
    ("net", "네트워크 직접 접속", r"\burlopen\(|HTTPS?Connection\(|\burllib2\b", ["pkm_plex_client", "pkm_net_r909", "pkm_health_r491", "pkm_pair_r930"]),
    ("open", "설정·YouTube·OTT 화면 열기", r'RunScript\([^"\']*(?:action=pkm_settings|pkm_open_screen_r628)', ["pkm_screens_r911"]),
    ("lost", "잃은 포커스 되찾기", r'import guard_key as|_pkm_guard_key', ["pkm_focus_audit"]),
    ("frames", "다른 스레드의 스택 읽기 (전체가 영원히 굳는다, R919)", r"_current_frames|_current_exceptions", []),
    ("stop", "재생 멈춤 (파이썬 stop 은 전체를 20초 굳힌다, R920)", r"(?:\b\w*player\w*|\bpl|\bPlayer\(\))\.stop\(\)|executebuiltin\([\"']PlayerControl\(Stop\)", ["pkm_pause_rule_r883"]),
    ("save", "json 저장 (dump 는 글자마다 파이썬이 돌아 큰 파일에서 화면이 늦는다. f.write(json.dumps()) 로, R921)", r"json\.dump\((?![^\n]*(?:indent|section_order|open\())", []),
    ("card", "창 목록의 카드 만들기 (화면 잠금 없이 만들어야 끊기지 않는다, R921)", r"xbmcgui\.ListItem\((?:label=|\"\"|r\.label)",
     ["pkm_livectl_r869", "pkm_default_impl", "pkm_musicvideo", "pkm_video_folder"]),
    ("gone", "지운 옛 코드", r'manual_preread|auto_preread|_pkm_open_return_video_fade_overlay_v1557\(|JumpPrewarm', ["pkm_return_fade_r140"]),
]


def count(root):
    out = {}
    for path in sorted(glob.glob(os.path.join(root, "resources", "lib", "*.py")) + glob.glob(os.path.join(root, "*.py"))):
        name = os.path.basename(path)[:-3]
        text = open(path, encoding="utf-8").read()
        text = re.sub(r'^\s*#.*$', "", text, flags=re.M)
        text = re.sub(r'"""(?:.|\n)*?"""', "", text)       # 설명글은 뺀다
        for key, _what, pattern, owners in RULES:
            n = 0 if name in owners else len(re.findall(pattern, text))
            if n:
                out.setdefault(key, {})[name] = n
    return out


def main():
    root, store = sys.argv[1], os.path.join(HERE, "rules.json")
    now = count(root)
    was = json.load(open(store, encoding="utf-8")) if os.path.exists(store) else {}
    bad = 0
    for key, what, _p, owners in RULES:
        for name, n in sorted(now.get(key, {}).items()):
            old = was.get(key, {}).get(name, 0)
            if n > old:
                bad += 1
                print("실패 [%s] %s.py: %d곳 (허용 %d) -> %s 를 쓰세요" % (what, name, n, old, owners[0] if owners else "공통 모듈"))
        print("%s: 아직 옛 자리 %d곳 (전에 %d곳)" % (what, sum(now.get(key, {}).values()), sum(was.get(key, {}).values())))
    if "--save" in sys.argv:
        json.dump(now, open(store, "w", encoding="utf-8"), ensure_ascii=False, indent=1, sort_keys=True)
    elif bad:
        sys.exit(1)


main()

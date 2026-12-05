# 배우 이름 자동 검사·보정 (R608) — NAS 설치 방법

NAS의 배우 DB 게시 작업(매일 04:00, `/volume1/docker/pkm-actor-master/scripts/publish_actor_master.sh`)에
"이름 검사·보정" 단계를 넣습니다. 게시할 때마다 배포본(`dist/actor_ko_master.db`)에 아래 순서로 적용됩니다.

1. `actor_name_overrides.json` (수동 수정표, tmdb 번호 기준) — 오늘 고친 44명 + UL 삭제
2. 약한 연결 삭제 — 1~3글자 영문 이름을 인물 검색으로만 찾았는데 TMDb 이름이 다른 경우 (UL → Damian Ul)
3. 이니셜 — "마이클 제 팍스" → "마이클 J. 폭스"
4. 직역 — June→6월, Cook→요리하다, White→하얀색, Judge→판사 … 를 소리 나는 대로
5. 띄어쓰기 — 원문은 띄어 썼는데 한글이 붙은 서양·일본 이름 (중국·한국·베트남 이름은 그대로)

고칠 수 없는 이름은 `name_reports/actor_name_report_날짜.txt`에 남고, **새로 들어온 배우가 맨 위**에 나옵니다.
마스터 DB(`data/actor_ko_master.db`)는 건드리지 않으므로, 규칙을 바꾸면 다음 게시 때 전체에 다시 적용됩니다.
바뀐 것이 없으면 배포본도 똑같이 나와서(같은 sha) 불필요한 게시는 생기지 않습니다.

## 파일 (kodiskin `tools/nas/`)
| 파일 | 하는 일 |
|---|---|
| `actor_name_fix.py` | 이름 검사·보정 (NAS `scripts/`로 복사) |
| `actor_name_overrides.json` | 수동 수정표 (NAS `scripts/`로 복사) |
| `actor_release_publish.sh` | 게시 스크립트. `--install` 하면 `scripts/publish_actor_master.sh`를 교체 (원본 자동 백업) |

## NAS에서 직접 실행할 명령 (SSH, 한 번만)
```sh
B=/volume1/docker/pkm-actor-master
R=/volume1/docker/PKM_KodiRepo/kodiskin      # $B/publish_repo 가 있으면 그쪽
cd $R && git pull -q origin master

# 1) 두 파일 복사
sudo cp $R/tools/nas/actor_name_fix.py $R/tools/nas/actor_name_overrides.json $B/scripts/

# 2) 시험 실행 (DB 안 바뀜). 첫 줄에 "수정 ... / 삭제 ..." 가 나오면 정상
cp $B/dist/actor_ko_master.db /tmp/actor_test.db
python3 $B/scripts/actor_name_fix.py /tmp/actor_test.db --dry-run \
    --overrides $B/scripts/actor_name_overrides.json --report /tmp/actor_name_report.txt
head -3 /tmp/actor_name_report.txt; rm -f /tmp/actor_test.db

# 3) 게시 스크립트 교체
sh $R/tools/nas/actor_release_publish.sh --check
sudo sh $R/tools/nas/actor_release_publish.sh --install

# 4) 바로 한 번 게시 (안 하면 다음 04:00 자동)
sudo sh $B/scripts/publish_actor_master.sh
ls -t $B/name_reports/ | head -3
```
- 시험 실행 첫 줄 예: `수정 152 (overrides 44, initials 87, glued 19, literal 2) / 삭제 1`
- 4)가 끝나면 kodiskin `Plexkm.KM/actor/manifest.json`이 바뀌고, 코디는 6시간 안에(또는 재시작 때) 새 DB를 받습니다.
- 수동 수정표를 고치면 1)의 복사만 다시 하면 됩니다.

## 수동 수정 추가
`actor_name_overrides.json`의 `actors`에 tmdb 번호로 넣습니다.
```json
"521": {"korean_name": "마이클 J. 폭스", "why": "이니셜"},
"935610": {"delete": true, "why": "잘못 연결"}
```

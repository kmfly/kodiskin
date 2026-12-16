# PKM 배우 DB 자동 갱신 (NAS Docker)

내 Plex 의 신규 배우만 TMDB·Wikidata·TranslateGemma 로 만들어 마스터 DB 에 추가하고 게시한다.
처음 실행 때 지금 게시된 DB 를 내려받아 마스터로 쓴다. NAS 포트는 열지 않는다.

## 설치 (Synology)
1. Container Manager 설치, 이 폴더를 `/volume1/docker/pkm-actor-updater` 에 복사
2. `env.example` 을 `.env` 로 복사하고 PLEX_TOKEN, TMDB_API_KEY, GITHUB_TOKEN 입력
3. SSH:
```sh
cd /volume1/docker/pkm-actor-updater
sudo docker compose up -d --build
sudo docker compose exec actor-updater python update.py --check   # 전부 [O] 인지
sudo docker compose exec actor-updater python update.py --bio-test  # 보류 소개를 채울 수 있는 비율
sudo docker compose exec actor-updater python update.py --once    # 시험 (PUBLISH=0)
```
4. `data/name_report.txt`, 로그의 "추가 N" 을 확인하고 `.env` 의 `PUBLISH=1` → `sudo docker compose up -d`
   (`--check` 로 쓰기 권한 다시 확인)

## 동작
- 매일 RUN_AT 에 새로 생기거나 바뀐 작품만 확인. 첫 실행은 전체를 확인해 오래 걸린다.
- 한 번에 MAX_PER_RUN 명까지 처리, 나머지는 다음 날.
- 인기작·신작(주간 인기, 개봉 예정, 방영 중, 인기 목록)의 주요 출연진도 미리 추가. 내 Plex 배우를 먼저 처리.
- 번역이 미뤄졌던 배우 소개를 하루 BIO_PER_RUN 명씩 채운다.
- 게시는 PUBLISH_DAYS(기본 7일)에 한 번. 바로 게시: `python update.py --once --publish-now`
- 게시본에 PlexKM 조회문용 색인을 넣어 DB 가 커져도 이름 조회가 느려지지 않게 한다.
- 작품의 TMDB 출연진에서 확인되는 배우만 추가. 못 찾으면 7일 이상 뒤 다시 시도.
- 드라마는 작품(시리즈) 출연진 기준. 회차별 단역은 대상이 아니다.
- 마스터 백업: `data/backup/` (최근 7개). 게시본은 GitHub Release 에도 남는다.
- 평점(왓챠·씨네21) 갱신은 포함하지 않는다.

# PKM 오라클 서버 작업 지시서 (2026-12-19 기준)

이 문서 하나로 다른 계정의 Claude(또는 사람)가 이어서 작업할 수 있게 쓴다.
대상: KM 의 PlexKM(Kodi 스킨) 배우 DB 자동 갱신, 평점(왓챠·씨네21) 복구를 **오라클 서버**로 옮기는 일.

---

## 0. 먼저 읽을 것 (배경 요약)

### PlexKM 이 DB 를 쓰는 방식
- 사용자 기기의 Kodi 애드온이 GitHub 의 manifest 를 보고, sha256 이 바뀌었을 때만 DB 를 내려받는다. 실패하면 기존 DB 를 그대로 쓴다.
  - 배우 DB: `service.pkm.actor` 가 `kmfly/kodiskin` 의 `Plexkm.KM/actor/manifest.json` 을 본다. 필드는 `actor.url`, `actor.sha256`, `actor.size`, `actor.actors`, `actor.version`.
  - 평점 DB: `service.pkm.ratings` 가 `kmfly/PKM-Ratings` 의 `manifest.json` 을 본다. 항목은 `cine21`, `watcha` (`actors` 항목은 옛날 것, 안 쓰임).
- 서버는 DB 를 **만들어 게시하는 역할만** 한다. PlexKM 실행은 서버에 의존하지 않는다.
- 사용자 요구: 이 작업이 PlexKM 을 느리게 하거나 프레임 드랍을 만들면 안 된다 → 게시본에 조회용 색인 + ANALYZE, 게시는 너무 자주 하지 않는다(기본 7일, 바뀐 게 있을 때만).

### 왜 오라클인가
- 예전엔 집 NAS(헤놀로지, i3-4130T 4스레드, 11GB) 에서 돌렸다. 2026-12-16 NAS 를 다시 밀면서(랜섬웨어) NAS 쪽 스크립트가 사라졌다.
- 지금은 NAS 가 외부 접속이 안 되고, 사용자가 **오라클 Plex 를 기준으로** 수집하기로 결정했다.
- 결정 (사용자):
  - 배우 DB: 오라클에서 수집·이름·번역·게시 전부.
  - 씨네21: 오라클에서 직접 (오라클 IP 에서 HTTP 200 확인).
  - 왓챠피디아: 오라클 IP 는 HTTP 403 (클라우드 IP 차단) → **Tailscale 로 집 NAS 를 거쳐 나가는 SOCKS5 중계**. 상용·무료 VPN/프록시로 우회하지 않는다.
  - 오라클 Plex·rclone 은 번역할 때 잠깐 멈춰도 된다. 오라클 Plex 는 평소 꺼 둬도 된다고 함.

### 서버 정보
| 항목 | 값 |
|---|---|
| 서버 | 오라클 클라우드 춘천 리전, `instance-ubuntu` |
| 공인 IP | 저장소에 적지 않음 (KM 에게 확인). Plex 웹: `http://<공인 IP>:32400/web` |
| Tailscale | 저장소에 적지 않음 (KM 에게 확인) |
| 사양 | Ampere A1 2 OCPU / 12GB (무료 한도가 2026-06 부터 2/12 로 줄어 이미 최대), 디스크 여유 약 40GB |
| 계정 | ubuntu (sudo) |
| Plex | systemd `plexmediaserver.service` |
| rclone | docker 컨테이너 `gds2` (구글 드라이브 → `/mnt/gds2`, Plex 미디어용). 메모리는 대부분 비울 수 있는 파일 캐시이고 실제 점유는 약 0.2GB (2026-12-27 실측) |
| 과금 | 무료 한도 안. 한도를 넘는 인스턴스/블록 스토리지를 새로 만들지 말 것 |

- 오라클 서버는 둘이다. 이 작업은 **작업 서버(위 공인 IP)** 에서 한다. <다른 서버> 는 다른 용도(인스턴스 생성 문제로 다른 계정에서 작업 중) — 건드리지 말 것.

### 접속 방법
- 이전 세션(Claude)은 KM 의 랩탑 브리지 VM 에 둔 키로 접속했다: `~/.pkmssh/id`, 래퍼 `~/.pkmssh/o` (= `ssh -i ~/.pkmssh/id ubuntu@<공인 IP>`). 오라클 ubuntu 계정 `~/.ssh/authorized_keys` 에 `claude-pkm` 이라는 이름으로 등록돼 있다.
- **다른 계정에서는 이 키를 쓸 수 없다.** 새로 접속하려면:
  1. 작업하는 쪽에서 키를 새로 만든다: `ssh-keygen -t ed25519 -C claude-pkm2 -f ~/.ssh/pkm_oracle`
  2. 공개키(`~/.ssh/pkm_oracle.pub` 한 줄)를 KM 에게 보여 주고, KM 이 오라클 쉘에서 `echo '그 한 줄' >> /home/ubuntu/.ssh/authorized_keys` 로 넣는다. (2026-12-18 에 KM 이 설명 문구를 그대로 붙여 넣은 적이 있으니, 실제 키 한 줄인지 확인 후 넣게 할 것)
  3. 끝나면 KM 이 지울 수 있게 안내: `sed -i '/claude-pkm2/d' /home/ubuntu/.ssh/authorized_keys`
- 키 없이 할 경우: KM 이 오라클 쉘에서 명령을 직접 실행하고 결과를 붙여 주는 방식.

### 비밀값 규칙
- TMDB 키, GitHub 토큰, Plex 토큰은 **서버의 `.env` 에만** 넣는다. 채팅·git·메모·문서에 쓰지 않는다. KM 이 채팅에 붙이면 쓰지 말라고 말하고 재발급을 권한다.
- GitHub 토큰: fine-grained, 저장소 `kmfly/kodiskin`, `kmfly/PKM-Ratings` 만, Contents = Read and write (릴리스 게시를 쓰면 이 권한으로 된다).
- Plex 토큰: 오라클 Plex 의 토큰 (KM 의 Plex 계정). PlexKM 애드온 설정에도 들어 있지만 서버 `.env` 에는 KM 이 직접 넣게 한다.

---

## 1. 지금 상태 (무엇이 이미 있나)

### 저장소 (`kmfly/kodiskin`, 공개)
| 경로 | 내용 |
|---|---|
| `tools/nas/actor_docker/` | NAS 용 배우 갱신 Docker. `update.py`(수집·번역·게시), `actor_name_fix.py`(게시 직전 이름 검사 R608), `actor_name_overrides.json`, `docker-compose.yml`, `env.example`, `README.md`. 가짜 응답으로만 시험됨, 실제 서버에서는 미확인 |
| `tools/oracle/media_ctl.sh` | 오라클 Plex + rclone(gds2) 안전하게 멈추기/켜기. `status / stop / start / test N`. 2026-12-18 오라클에서 5/5 통과 |
| `tools/oracle/bench.sh`, `bench_samples.json` | 오라클 번역 속도 실측 스크립트 (끝나면 자동 복구) |
| `tools/pc/actor_translate/` | 집 PC(RTX 5070) 일괄 번역 도구 `bulk.py` (compare/run/finish/status), `run_night.ps1`(밤샘 자동 재시작), `run_after.ps1` |
| `tools/oracle/r788_reference/` | 2026-12-18 최종 DB 를 만든 이름 결정 규칙 `decide.py`, 조립 `build.py`, 발음기호 정리 `ipafix.py` (참고용, 경로는 당시 임시 폴더 기준) |
| `Plexkm.KM/actor/manifest.json` | 지금 게시된 배우 DB 정보 |

### 지금 게시된 배우 DB (R788i)
- 23,164명, 49,991,680 바이트, sha256 `b97185d7a792ead2a86b98b212656946fcb59ff2e85a2fac567cbf1f4a28d811`
- 위치: `kmfly/PKM-Ratings` 의 **`actor-db` 브랜치** (커밋 하나짜리, 강제 푸시) → manifest url = 커밋 고정 raw 주소 `https://raw.githubusercontent.com/kmfly/PKM-Ratings/4a4c07d80269c24c45af47eff03fefc520ca29d5/actor_ko_master.db`
- 바로 전 판: `actor-db-prev` 브랜치 (9d53fa35). 그 전 릴리스 `actor-master-0cce8c58277b` 도 되돌리기용으로 남아 있음.
- 브랜치 방식을 쓴 이유: 당시 Claude 클라우드 세션이 GitHub 릴리스 생성을 거부당해서(HTTP 403 "not permitted for this session type"). **KM 토큰으로 서버에서 실행하면 릴리스 게시도 된다.**
- raw.githubusercontent 는 몇 분 캐시된다 → 서버가 받을 때는 항상 커밋 고정 주소를 쓴다.

### 배우 DB 품질 작업 결과 (12-16 ~ 12-18)
- 소개: 집 PC 에서 translategemma:12b 로 14,571명 재번역 (실패 280). 스킨에 보이는 한글 소개 13,324 → 15,066.
- 이름: 약 4,190명 교정 (위키데이터·한국어 위키 근거 2,981, 두 모델 일치 1,185, 깨진 이름 22).
- 발음기호(IPA)·괄호 안 원어 표기 363개 정리 (R788i). 원어가 문장 중간에 섞인 16개는 재번역 대상.
- 플러그인은 한글 12자 미만, 또는 한글 비율 35% 미만인 소개를 숨긴다.

### 오라클 실측 (2026-12-18, translategemma:12b, Plex·gds2 멈춘 상태)
- 메모리 최대 9.0GB / 11.65GB. 속도 약 2 토큰/초, 모델 불러오기 254초.
- 154자 약 50초, 285자 79초, 609자 153초 → **소개 1명 1~2분**. 품질은 집 PC 12b 와 같음.
- 결론: 하루 신규 수십 명은 충분, 대량(수천 명)은 집 PC 가 맞다.
- 주의: gds2 를 멈췄다 켜면 `/mnt/gds2 file exists` 로 실패할 수 있다 → `umount -l /mnt/gds2; fusermount -uz /mnt/gds2` 후 시작. `media_ctl.sh` 에 이미 들어 있음.
- 주의: `pkill -f` 로 프로세스를 죽이면 자기 ssh 세션까지 죽을 수 있다. 컨테이너는 이름으로 `docker rm -f`.

### 2026-12-18 랩탑 확인 (오라클 Plex 17개 라이브러리)
- 출연진 17만 건, 배우 68,605명 기준: 한글 이름 89% (주연급 93%). DB 에 있는 주연급의 86% 는 한글 소개.
- **DB 에 없는 배우 16,103명** (출연 건수 10.8%, 주연급 7.1%). 대부분 인도·스페인·일본 작품 조연 (예: Vihaan Samat, Diego Martín, Shuzo Ohira, 스타맨의 Robert Phalen). 원인: DB 를 집 NAS Plex 기준으로 만들었기 때문.
- TMDB 는 배역(role) 이름을 한글로 주지 않는다. TMDB ko-KR 은 유명 배우 이름은 이미 한글로 준다.

---

## 2. 할 일 (순서대로)

### 작업 A. 오라클에 배우 갱신 도커 올리기 (가장 먼저)

목표: 매일 밤 오라클 Plex 의 새 배우만 처리해 마스터 DB 에 넣고, 바뀐 게 있으면 7일에 한 번 게시.

1. **폴더 준비** (오라클)
   ```sh
   sudo mkdir -p /opt/pkm-actor && sudo chown ubuntu: /opt/pkm-actor && cd /opt/pkm-actor
   git clone --depth 1 https://github.com/kmfly/kodiskin src
   cp -r src/tools/nas/actor_docker/* . && cp src/tools/oracle/media_ctl.sh .
   cp env.example .env   # KM 이 값을 직접 넣는다 (아래)
   ```
   - 번역 모델은 `/opt/pkm-translator/models` 에 이미 받아 둔 translategemma:12b 가 있을 수 있다 (12-18 실측 때 받음, 약 8GB). 있으면 compose 의 ollama 볼륨을 그 경로로 잡아 다시 받지 않는다.

2. **`.env` 값** (KM 이 서버에서 직접 입력)
   - `PLEX_URL=http://127.0.0.1:32400` (같은 서버)
   - `PLEX_TOKEN=` / `TMDB_API_KEY=` / `GITHUB_TOKEN=`
   - `TRANSLATE_MODEL=translategemma:12b` (4b 는 품질이 확실히 낮음 — 12-16 비교)
   - `RUN_AT=03:30` 처럼 밤 시간, `PUBLISH=0` 으로 시작, `PUBLISH_DAYS=7`, `MAX_PER_RUN=200`, `BIO_PER_RUN=100`

3. **코드 고칠 것 (NAS 판 → 오라클 판)** — 커밋해서 저장소에 남길 것 (`tools/oracle/actor_docker/` 로 새로 두는 것을 권함)
   1. **번역 전후 Plex·rclone 멈추기/켜기.** 번역할 배우가 있을 때만: `media_ctl.sh stop` → 번역기(ollama) 켜기 → 번역 → 번역기 끄기 → `media_ctl.sh start`. 오류·중단에도 복구가 꼭 돌게 (bench.sh 의 `trap restore EXIT` 처럼). 컨테이너 안에서 호스트 systemctl·docker 를 못 부르므로, **수집(Plex 필요) → Plex 멈춤 → 번역 → Plex 켬** 순서를 호스트의 cron 스크립트가 조립하는 방식이 안전하다:
      - `update.py --collect-only` (새로 추가: 수집·TMDB·이름까지, 번역은 보류로 남김) — Plex 켜진 상태
      - `media_ctl.sh stop` → `docker compose up -d ollama` → `update.py --translate-only` → `docker compose stop ollama` → `media_ctl.sh start`
      - `update.py --publish-if-due`
   2. **번역기 교체**: `update.py` 의 `translate()` 가 아직 단순 호출이다. `tools/pc/actor_translate/translator.py`(조각 나눔·검사·재시도·문장 단위 재시도·이름 치환, 같은 파일 하나만 둠 — Docker 에 넣을 때 복사)를 연결하고, `tools/oracle/r788_reference/ipafix.py` 의 `strip_ipa` 를 번역 전 정리에 넣는다 (집 PC 판 `tools/pc/actor_translate/translator.py` 에는 이미 들어 있다 — 그 파일을 기준으로 맞출 것). TMDB 출연작 영어 제목 → 한국어 제목 치환(R788b)도 집 PC 판에 있다.
   3. **메모리 상한**: ollama 컨테이너 `mem_limit: 10g`, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=1`, `num_ctx 2048`. 번역이 끝나면 컨테이너를 내린다 (평소엔 꺼져 있는 게 정상).
   4. **이름 규칙**: 새 배우 이름은 R788 규칙을 따른다 (`r788_reference/decide.py` 참고).
      - 순서: 위키데이터 한국어 라벨·한국어 위키 제목 → TMDB ko-KR 이름 → (근거가 없을 때만) 모델 표기.
      - 쓰지 않는 것: TMDB 다른 이름(aka, 한국 배우 본명이 섞임: 호란→최수진), Plex 의 기계 번역 한글 이름(잭천사), 한국 배우의 위키데이터(다른 사람이 연결된 경우: 김수오→김진우).
      - 한국 배우(출생지 Korea/서울/부산 등, 또는 원래 이름이 한글)는 깨진 이름만 교체.
      - 위키데이터는 1.5초 간격, 429 면 기다렸다 다시 (12-17 에 429 로 30% 가 빠진 적 있음).
      - 게시 직전 `actor_name_fix.py` (R608 규칙) 도 그대로 돈다.
   5. **게시 방식 정하기**: `update.py publish()` 는 Release 방식이다. 서버에서는 KM 토큰으로 릴리스가 되므로 **Release 방식 그대로 쓰는 것을 권한다** (판마다 남아 되돌리기 쉽다). manifest url 이 릴리스 주소로 바뀌어도 `service.pkm.actor` 는 url·sha256 만 보므로 문제없다. 브랜치 방식(`actor-db`)을 유지하려면 publish() 를 바꿔야 한다. 어느 쪽이든 하나로 정하고 문서에 적을 것 (KM 이 "언제는 릴리즈, 언제는 저장소?" 하고 헷갈려한 적이 있음).
   6. **안전장치 (이미 있음, 유지)**: 배우 수가 20명 넘게 줄면 게시 안 함, 올린 파일을 다시 받아 sha 확인 후에만 manifest 변경, `data/backup/` 최근 7개.
   7. **게시본 색인**: `add_indexes()` + ANALYZE + VACUUM 유지 (없는 이름 1건 조회 약 65ms → 0.03ms).

4. **시험 순서**
   ```sh
   docker compose up -d --build
   docker compose exec actor-updater python update.py --check      # 전부 [O]
   docker compose exec actor-updater python update.py --once       # PUBLISH=0, data/dist 에만 결과
   ```
   - `data/name_report.txt` 와 로그의 "추가 N" 확인. 바뀌는 이름 표본을 KM 에게 보여 준 뒤 `PUBLISH=1`.
   - 무결성: `sqlite3 data/dist/actor_ko_master.db 'pragma integrity_check'`
   - 게시 후 랩탑 PlexKM 에서 확인 (Kodi 시작 후 몇 초 안에 새 DB 를 받아야 함, sha 일치).

5. **예약 실행**: 호스트 cron (`crontab -e`, ubuntu 또는 root). 예: `30 3 * * * /opt/pkm-actor/run_nightly.sh >> /opt/pkm-actor/logs/nightly.log 2>&1`. 로그는 30일치만 남기게.

### 작업 B. 밀린 누락 배우 16,103명 (작업 A 를 켜기 전에 정할 것)

오라클로 돌리면 소개 1명 1~2분 → 2주 넘게 걸리고 그동안 매일 Plex 를 멈춰야 한다. 권하는 방법:
1. 오라클에서 `--collect-only` 로 **이름까지만** 전부 넣는다 (TMDB·위키데이터 호출만, 번역 없음). 위키데이터 1.5초 간격이면 약 7시간. 이름은 이것만으로 한글이 된다.
2. 보류된 소개 목록(영어 원문 포함)을 파일로 내보낸다 (`update.py --export-pending pending.json` 같은 명령 추가).
3. 집 PC(RTX 5070, `C:\Users\flypi\pkm_build\actor_translate`)에서 `bulk.py` 로 하룻밤 번역 (12b 약 4초/명 → 16,000명 약 18시간). `bulk.py` 에 pending.json 을 읽는 입력 모드를 추가해야 한다. 집 PC 의 TMDB 키는 `tmdb_key.txt` 에만 있음(커밋 금지).
4. 결과(results.db)를 오라클로 옮겨 마스터에 반영 → 게시.
- 집 PC 는 KM 이 켜 두면 원격(Claude 데스크톱 앱 브리지)으로 실행 가능. 밤샘 안전장치는 `run_night.ps1` 참고 (자동 재시작, Ollama 재시작, 절전 막기).
- KM 에게 확인할 것: 집 PC 를 켤 수 있는 시간.

### 작업 C. 평점 복구 (배우 작업이 끝난 뒤 — KM 지시)

상태: 왓챠 12/13, 씨네21 12/7 이후 갱신 없음. NAS 실행 스크립트(PKM_Watcha_Master, PKM_Cine21_Master, PKM_Plex_*_Source_Sync, watcha/cine21_auto_publish.sh, publish_pkm_ratings_repo_v0.2.sh)는 랜섬웨어로 사라졌다 (집 PC `C:\Download\nas-tools-main\...\nas_backup` 에 이름만 있음). 옛 원본 일부: 집 PC `C:\Download\pkm_nas_build\cine21_auto_publish.sh`, `pkm_build_share.tgz` (있으면 먼저 확인).

빌더 코드는 플러그인 안에 남아 있다: 최신 `Plexkm.KM/zip/plugin.video.km/plugin.video.km-<버전>.zip` 의 `resources/lib/pkm_watcha_build_fix11.py`, `pkm_cine21_import.py`, `pkm_cine21.py`.

예전 동작 (프로젝트 문서 pkm_nas_build_2026-10-28 기준):
| 작업 | 주기 | 동작 |
|---|---|---|
| 왓챠 | 매일 (23시간 간격 확인) | Plex 영화 목록 동기화 → Playwright 증분 수집 → DB sha 가 다르면 Release `watcha-vYYYY.MM.DD` + manifest 갱신 |
| 씨네21 | 7일 | 전체 수집(약 2시간) → 평점 내용 지문(content_sha256)이 다를 때만 Release `cine21-vYYYY.MM.DD` + manifest. **기존 대비 95% 미만이면 게시하지 않고 이전 DB 유지** |
- 플러그인은 씨네21 sha 가 바뀌면 전체를 다시 가져온다 → 내용이 바뀔 때만 게시.
- 지금 manifest: `kmfly/PKM-Ratings/manifest.json` (cine21 2026.12.07 26,046,464 바이트, watcha 2026.12.13 11,931,648 바이트).

할 일:
1. 오라클에 `/opt/pkm-ratings` 로 Docker(Playwright 1.55 이미지) 구성. 입력은 오라클 Plex 영화 목록.
2. 씨네21: 오라클에서 직접 수집. 요청 간격 유지.
3. 왓챠: **Tailscale 로 집 NAS 를 거쳐 나가는 SOCKS5 중계.**
   - 집 NAS 에 Tailscale 설치·로그인 → NAS 에 SOCKS5 서버(예: microsocks 컨테이너, Tailscale 주소에만 열기) 또는 NAS 를 exit node 로.
   - 오라클 왓챠 수집기만 `socks5h://<NAS Tailscale IP>:1080` 을 쓰게 (Playwright `proxy` 설정). 오라클 전체 트래픽은 바꾸지 않는다.
   - KM 에게 할 일: NAS 에 Tailscale 설치 (DSM 패키지 센터), 같은 Tailscale 계정으로 로그인.
4. 수집 주기 (KM 결정): 예전처럼 무리 없이 — 새 작품은 매일, 기존 평점은 하루 소량씩 순환, 요청 간격 유지.
5. 게시: Release + manifest (PKM-Ratings). 95% 안전장치 유지.

### 작업 D. 나중에 (KM: 배우 작업 끝난 뒤)
- 스킨 설정 → 정보에 배우 DB·왓챠·씨네21 게시 날짜 / 기기 적용 시각 / 마지막 확인 표시, 3일 넘으면 주황색. 서비스가 이미 받는 manifest 정보를 쓰고, 설정 화면을 열 때만 읽는다 (플러그인 작업, 오라클 아님).
- 필요하면 디스코드/텔레그램 알림 (서버 작업 실패 시).
- 원어가 문장 중간에 섞인 소개 16개, 번역 실패 280개 재번역.
- DB 이름 오류 메모: 스티븐 로보(1224828)가 "스튜어트 로보"로 틀렸던 것, 김베르미 와일즈-페이즐리(70696), 파완 캘런(237048) — R788 이후 상태 확인.
- 한국 작품의 로마자 배역 이름 → 한글 (플러그인, 표 기반, 확실치 않으면 영어 유지). 원래 순서는 오라클 도커 앞이었음.
- 외국 작품 배역 번역 여부: KM 미결정 (12-07 에는 "영문 배역은 자동 번역하지 않는다"로 정했었음). 한다면 집 PC 로 미리 번역해 "작품+배우" 단위 배역 DB 를 따로 만든다 (영문 배역 36,880건, 서로 다른 배역 30,545개).

---

## 3. 지켜야 할 것
- 무료 한도 안에서만. 새 유료 자원을 만들지 않는다.
- **구글 마운트(gds2)는 번역 중에도 끊지 않는다** (2026-12-27 사용자 결정). 끊긴 동안 FF 스캔이 돌면 빈 폴더를 보게 된다. 위 작업 A 의 'rclone 멈추기'는 옛 방식이다. `media_ctl.sh stop` 은 monit 과 Plex 만 멈춘다 (monit 이 멈춘 Plex 를 다시 켜기 때문). 번역은 2시간까지, 첫 스캔 06:05 전에 끝나야 한다.
- 오라클 Plex 를 멈춘 뒤에는 반드시 다시 켠다 (원래 상태로). `media_ctl.sh start` 는 마운트 확인 후에만 Plex 를 켠다.
- 비밀값은 `.env` 에만. 저장소에 올리지 않는다.
- 게시 전 무결성 확인, 배우 수 감소 검사, 올린 파일 sha 재확인.
- PlexKM 쪽 성능에 영향이 없게: 게시본 색인, 게시 간격.
- 오라클 Plex 에서 "휴지통 비우기"는 파일을 확인하기 전에는 누르지 않는다 (아카이브 라이브러리).
- 사용자 표시 문구에서는 "쉴드TV" 대신 "안드로이드 기기".
- 작업 기록은 프로젝트 문서(claude/pkm_handoff_날짜_번호_내용.md)로 남긴다.

## 4. 참고 문서 (claude.ai 프로젝트 "PKM(Kodi Skin)")
- `claude/pkm_handoff_2026-12-16_R786_actor_docker.md` — 배우 도커·번역·이름 작업 전체 기록
- `claude/pkm_handoff_2026-12-18_R789_exit_watchdog_age.md` — 오라클 Plex 로 랩탑 초기 동기화·배우 확인
- `claude/pkm_nas_build_2026-10-28.md` — 예전 NAS 예약 작업·폴더 구성
- 저장소 `tools/nas/actor_docker/README.md`, `tools/pc/actor_translate/README.md`

# 평점 자동 수집 (오라클)

| | 주기 | 스크립트 |
|---|---|---|
| 씨네21 | 7일 | `run_cine21.sh` → `cine21_build.py` |
| 왓챠 | 매일 | `run_watcha.sh` → 도커(Playwright) 안 `watcha_build.py` |

왓챠 수집이 한 작품에서 10분 넘게 멈추면 스스로 끝내고 새 브라우저로 이어서 한다 (최대 4번). 수집은 3시간, 전체는 4시간까지 (2026-12-27).

왓챠는 클라우드 IP 를 막아서, 왓챠 접속만 집 NAS 를 거쳐 나간다 (Tailscale + SOCKS5). 오라클의 다른 통신은 그대로.

## 1. NAS
1. 패키지 센터 → Tailscale 설치 → 로그인.
2. SSH 로 NAS 에 들어가 중계를 켠다. NAS 의 Tailscale 주소에서만 받는다 (집 안 다른 기기·바깥에서는 못 씀).
   ```
   B=$(ip -4 addr | grep -o '100\.[0-9.]*' | head -1); echo $B
   sudo docker run -d --name pkm-socks --restart unless-stopped --network host alpine:edge \
     sh -c "apk add --no-cache --repository=https://dl-cdn.alpinelinux.org/alpine/edge/testing microsocks && exec microsocks -i $B -p 1080"
   ```
   (127.0.0.1 로 두면 Tailscale 로 들어온 접속이 닿지 않는다. microsocks `-w` 는 비밀번호가 있어야 해서 못 쓴다)
3. 오라클에서 시험: `curl -s -o /dev/null -w "%{http_code}\n" -x socks5h://<NAS Tailscale IP>:1080 https://pedia.watcha.com/ko` → 200

## 2. 오라클
0. 코드가 없으면(`check.sh` 첫 줄이 "없음"): `sudo git clone --depth 1 https://github.com/kmfly/kodiskin /opt/pkm-actor/src`
1. Tailscale: `curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up` (NAS 와 같은 계정)
2. `/opt/pkm-actor/.env` 에 `GITHUB_TOKEN=` (fine-grained, kmfly/kodiskin·kmfly/PKM-Ratings, Contents 읽기·쓰기), `CINE21_PUBLISH=1`
3. `/opt/pkm-ratings/.env` (chmod 600):
   ```
   WATCHA_PROXY=socks5://<NAS Tailscale IP>:1080
   WATCHA_PUBLISH=1
   ```
4. root crontab (`sudo crontab -e`):
   ```
   50 6 * * * /opt/pkm-actor/src/tools/oracle/ratings/run_watcha.sh >> /opt/pkm-ratings/data/run_watcha.log 2>&1
   10 5 * * 1 /opt/pkm-actor/src/tools/oracle/ratings/run_cine21.sh >> /opt/pkm-ratings/data/run.log 2>&1
   ```
5. 확인: `sudo bash /opt/pkm-actor/src/tools/oracle/check.sh`

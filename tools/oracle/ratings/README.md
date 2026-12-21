# 평점 자동 수집 (오라클)

| | 주기 | 스크립트 |
|---|---|---|
| 씨네21 | 7일 | `run_cine21.sh` → `cine21_build.py` |
| 왓챠 | 매일 | `run_watcha.sh` → 도커(Playwright) 안 `watcha_build.py` |

왓챠는 클라우드 IP 를 막아서, 왓챠 접속만 집 NAS 를 거쳐 나간다 (Tailscale + SOCKS5). 오라클의 다른 통신은 그대로.

## 1. NAS
1. 패키지 센터 → Tailscale 설치 → 로그인.
2. SSH 로 NAS 에 들어가 중계를 켠다. NAS 자신(127.0.0.1)에서만 받는다 — DSM Tailscale(사용자 공간 방식)이 Tailscale 로 들어온 접속을 NAS 자신에게 넘겨준다. 집 안 다른 기기는 못 쓴다. (microsocks 의 `-w` 는 아이디·비밀번호가 있어야 하고, 브라우저는 SOCKS 비밀번호를 못 쓴다)
   ```
   sudo docker run -d --name pkm-socks --restart unless-stopped --network host alpine:edge \
     sh -c "apk add --no-cache --repository=https://dl-cdn.alpinelinux.org/alpine/edge/testing microsocks && exec microsocks -i 127.0.0.1 -p 1080"
   ```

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
   50 4 * * * /opt/pkm-actor/src/tools/oracle/ratings/run_watcha.sh >> /opt/pkm-ratings/data/run_watcha.log 2>&1
   10 5 * * 1 /opt/pkm-actor/src/tools/oracle/ratings/run_cine21.sh >> /opt/pkm-ratings/data/run.log 2>&1
   ```
5. 확인: `sudo bash /opt/pkm-actor/src/tools/oracle/check.sh`

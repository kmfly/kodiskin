# PlexKM YouTube Key Maker 소스

PlexKM YouTube 화면에 필요한 API 키와 OAuth 클라이언트(TV용)를 자동으로 만드는 Windows 프로그램의 소스입니다.
사용 방법은 저장소 첫 화면(README)의 YouTube 연결 3줄을 보세요.

- 파일: `gui.py` (프로그램 전체), `requirements.txt`
- v0.2 추가: **TV로 보내기** (TV의 4자리 코드를 입력하면 같은 공유기(유선·무선 모두)의 PlexKM 쉴드로 바로 전송)

## 직접 실행 (파이썬)

Python 3.10 이상, Chrome 또는 Edge 가 필요합니다.

```
cd ytkeygen
python -m pip install -r requirements.txt
python gui.py
```

## exe 만들기

`ytkeygen/gui.py` 를 master 에 올리면 GitHub Actions(`.github/workflows/ytkeygen.yml`)가 exe 를 만들어 `ytkeygen-v<APP_VERSION>` 릴리즈에 올립니다. 아래는 직접 만들 때만.

### 직접 만들기 (Windows)

명령 프롬프트나 PowerShell에서:

```
cd ytkeygen
python -m pip install -r requirements.txt
python -m PyInstaller --noconfirm --onefile --windowed --name PlexKM_YouTube_Key_Maker --collect-all customtkinter --collect-all playwright gui.py
```

- 결과: `dist\PlexKM_YouTube_Key_Maker.exe`
- `pyinstaller` 명령이 인식되지 않으면 위처럼 `python -m PyInstaller` 로 실행하세요. (`py` 런처를 쓰면 `py -m ...`)
- `--collect-all customtkinter`(화면 테마 파일)와 `--collect-all playwright`(브라우저 제어 드라이버)가 빠지면 exe가 실행 직후 꺼지거나 브라우저 단계에서 오류가 납니다.
- 실행하자마자 꺼지면 `--windowed` 를 빼고 빌드하면 콘솔에 오류가 보입니다.
- 코드가 Playwright의 브라우저 자동 다운로드를 막아 두었고 PC의 Chrome/Edge를 씁니다. 브라우저를 exe에 넣을 필요는 없습니다.
- 바꾼 곳은 `gui.py` 맨 위 `APP_VERSION` 의 버전 숫자와, 릴리즈 태그(`ytkeygen-v0.x`)를 맞춥니다.

## 릴리즈 올리기

1. GitHub 저장소의 **Releases → Draft a new release** 에서 새 태그(예: `ytkeygen-v0.2`)를 만듭니다.
2. `PlexKM_YouTube_Key_Maker.exe` 와 소스 zip(`PlexKM_YouTube_Key_Maker_src_v0.2.zip`)을 첨부합니다.
3. 새 태그로 올렸다면 다운로드 주소를 쓰는 곳도 함께 고칩니다: 루트 `README.md`, 앱 안의 `pkm_youtube_guide_pages.py` 의 `KEYGEN_RELEASES`.

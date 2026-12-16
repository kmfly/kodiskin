# 배우 소개 일괄 번역 (집 PC, GPU)

1. Ollama 설치: https://ollama.com/download (Windows). 설치하면 백그라운드에서 켜져 있음
2. Python 3 설치: https://www.python.org/downloads/ (설치 때 "Add python.exe to PATH" 체크)
3. PowerShell 에서 이 폴더로 이동
   cd $HOME\pkm_build\actor_translate
4. 모델 비교 (배우 10명, 결과는 compare.html)
   python bulk.py compare translategemma:4b translategemma:12b
5. 고른 모델로 전부 번역 (멈춰도 다시 실행하면 이어서)
   python bulk.py run translategemma:12b
6. 진행 상황
   python bulk.py status

- TMDB 키는 처음 한 번 물어봄 (저장 안 함)
- 결과는 results.db 에만 저장. 배우 DB 반영과 게시는 따로 함

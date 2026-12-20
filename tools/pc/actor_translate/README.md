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

## R821~R825 한꺼번에 (12-20)
    powershell -ExecutionPolicy Bypass -File .\run_gpu_all.ps1
- R821 소개 다시 번역 → R822 배역 → R824 출생지(gemma3:12b) → R825 소개 없는 배우 다시 찾기(TMDB 다국어 소개 → translategemma:12b)
- run_r821_r822.ps1 이 돌고 있으면 끝날 때까지 기다린다. 끝난 단계는 건너뛴다
- 결과: retrans_r821.db, roles_r822.db, places_r824.db, bios_r825.db / 로그 run_gpu_all.log

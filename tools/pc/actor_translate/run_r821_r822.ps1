# 집 PC: 배우 소개 다시 번역(R821) → 배역 이름 번역(R822) 을 이어서 한다. 켜 두고 자리를 비워도 됨.
# 실행: powershell -ExecutionPolicy Bypass -File .\run_r821_r822.ps1
# 끊기면(재부팅 등) 같은 명령으로 다시 실행 — 끝난 것은 건너뛰고 이어서 한다.
Set-Location $PSScriptRoot
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$OutputEncoding = [Text.Encoding]::UTF8
$log = "run_r821_r822.log"
function Step($script, $flag, $title) {
    "$(Get-Date -Format 'HH:mm:ss') ===== $title =====" | Tee-Object -FilePath $log -Append
    for ($n = 1; $n -le 30; $n++) {
        if (Test-Path $flag) { break }
        python $script 2>&1 | Tee-Object -FilePath $log -Append
        if (Test-Path $flag) { break }
        "$(Get-Date -Format 'HH:mm:ss') 멈춤, 1분 뒤 다시 시작 ($n)" | Tee-Object -FilePath $log -Append
        Start-Sleep 60
    }
}
Step "retrans_r821.py" "retrans_r821_done.flag" "1/2 배우 소개 다시 번역 (344명, 약 30~40분)"
Step "roles_r822.py" "roles_r822_done.flag" "2/2 배역 이름 번역 (조각 약 9만 개, 5~8시간 예상)"
python retrans_r821.py status 2>&1 | Tee-Object -FilePath $log -Append
python roles_r822.py status 2>&1 | Tee-Object -FilePath $log -Append
"$(Get-Date -Format 'HH:mm:ss') ===== 모두 끝. Claude 에게 알려 주세요 =====" | Tee-Object -FilePath $log -Append

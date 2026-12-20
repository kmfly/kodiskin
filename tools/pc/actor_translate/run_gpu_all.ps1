# 집 PC GPU 작업을 차례로 모두 한다. 켜 두고 자리를 비워도 됨.
#   R821 배우 소개 다시 번역 → R822 배역 이름 → R824 출생지 → R825 소개 없는 배우 다시 찾아 번역
# 실행: powershell -ExecutionPolicy Bypass -File .\run_gpu_all.ps1
# - 끝난 단계(*_done.flag)는 건너뛴다. 끊기면 같은 명령으로 다시 실행.
# - run_r821_r822.ps1 이 이미 돌고 있으면 그것이 끝날 때까지 기다렸다가 R824 부터 한다 (같이 돌지 않음).
Set-Location $PSScriptRoot
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$OutputEncoding = [Text.Encoding]::UTF8
$log = "run_gpu_all.log"

function Busy($pattern) {
    $me = $PID
    @(Get-CimInstance Win32_Process | Where-Object {
        $_.ProcessId -ne $me -and $_.CommandLine -and $_.CommandLine -match $pattern }).Count -gt 0
}

if (Busy 'run_r821_r822\.ps1|retrans_r821\.py|roles_r822\.py') {
    "$(Get-Date -Format 'HH:mm:ss') run_r821_r822 이 돌고 있음, 끝나기를 기다림" | Tee-Object -FilePath $log -Append
    while (Busy 'run_r821_r822\.ps1|retrans_r821\.py|roles_r822\.py') { Start-Sleep 60 }
}

function Step($script, $flag, $title) {
    "$(Get-Date -Format 'HH:mm:ss') ===== $title =====" | Tee-Object -FilePath $log -Append
    for ($n = 1; $n -le 30; $n++) {
        if (Test-Path $flag) { "  이미 끝남, 건너뜀" | Tee-Object -FilePath $log -Append; break }
        python $script 2>&1 | Tee-Object -FilePath $log -Append
        if (Test-Path $flag) { break }
        "$(Get-Date -Format 'HH:mm:ss') 멈춤, 1분 뒤 다시 시작 ($n)" | Tee-Object -FilePath $log -Append
        Start-Sleep 60
    }
}

Step "retrans_r821.py" "retrans_r821_done.flag" "1/4 R821 배우 소개 다시 번역 (344명, 30~40분)"
Step "roles_r822.py"   "roles_r822_done.flag"   "2/4 R822 배역 이름 번역 (5~8시간)"
Step "places_r824.py"  "places_r824_done.flag"  "3/4 R824 출생지 한글 (약 8,400개, 30분 안팎)"
Step "bios_r825.py"    "bios_r825_done.flag"    "4/4 R825 소개 없는 배우 17,389명 다시 찾기 + 번역 (TMDB 30분 + 번역 찾은 수에 따라 수 시간)"
foreach ($s in "retrans_r821.py", "roles_r822.py", "places_r824.py", "bios_r825.py") {
    python $s status 2>&1 | Tee-Object -FilePath $log -Append
}
"$(Get-Date -Format 'HH:mm:ss') ===== 모두 끝. Claude 에게 run_gpu_all.log 를 알려 주세요 =====" | Tee-Object -FilePath $log -Append

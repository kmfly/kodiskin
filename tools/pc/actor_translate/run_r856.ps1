# R856 옛 지명 출생지 다시 번역. run_gpu_all.ps1 (R825) 이 끝나기를 기다렸다가 돈다. 켜 두고 자리를 비워도 됨.
# 실행: powershell -ExecutionPolicy Bypass -File .\run_r856.ps1
Set-Location $PSScriptRoot
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$OutputEncoding = [Text.Encoding]::UTF8
$log = "run_r856.log"
function Busy($pattern) {
    $me = $PID
    @(Get-CimInstance Win32_Process | Where-Object {
        $_.ProcessId -ne $me -and $_.CommandLine -and $_.CommandLine -match $pattern }).Count -gt 0
}
if (Busy 'run_gpu_all\.ps1|bios_r825\.py|places_r824\.py|roles_r822\.py|retrans_r821\.py') {
    "$(Get-Date -Format 'HH:mm:ss') GPU 작업(R825)이 돌고 있음, 끝나기를 기다림" | Tee-Object -FilePath $log -Append
    while (Busy 'run_gpu_all\.ps1|bios_r825\.py|places_r824\.py|roles_r822\.py|retrans_r821\.py') { Start-Sleep 60 }
}
"$(Get-Date -Format 'HH:mm:ss') ===== R856 옛 지명 출생지 (약 230개, 5분 안팎) =====" | Tee-Object -FilePath $log -Append
for ($n = 1; $n -le 10; $n++) {
    if (Test-Path "places_r856_done.flag") { break }
    python places_r856.py 2>&1 | Tee-Object -FilePath $log -Append
    if (Test-Path "places_r856_done.flag") { break }
    Start-Sleep 60
}
python places_r856.py status 2>&1 | Tee-Object -FilePath $log -Append
"$(Get-Date -Format 'HH:mm:ss') ===== 끝. Claude 에게 run_r856.log 를 알려 주세요 =====" | Tee-Object -FilePath $log -Append

# 지금 돌아가는 run_night.ps1 이 끝나면 이어서 마무리 작업을 한다. 새 PowerShell 창에서 실행해 두고 자리를 비워도 됨
# 실행: powershell -ExecutionPolicy Bypass -File .\run_after.ps1
Set-Location $PSScriptRoot
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$OutputEncoding = [Text.Encoding]::UTF8
"$(Get-Date -Format 'HH:mm:ss') 밤 작업이 끝나기를 기다림"
while ($true) {
    $busy = Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
        Where-Object { $_.CommandLine -match 'bulk\.py run' }
    if ((Test-Path done.flag) -and -not $busy) { break }
    Start-Sleep 60
}
"$(Get-Date -Format 'HH:mm:ss') 마무리 시작" | Tee-Object -FilePath after.log -Append
Remove-Item finish.flag -ErrorAction SilentlyContinue
for ($n = 1; $n -le 50; $n++) {
    python bulk.py finish translategemma:12b 2>&1 | Tee-Object -FilePath after.log -Append
    if (Test-Path finish.flag) { break }
    "$(Get-Date -Format 'HH:mm:ss') 멈춤, 1분 뒤 다시 시작 ($n)" | Tee-Object -FilePath after.log -Append
    Start-Sleep 60
}
python bulk.py status 2>&1 | Tee-Object -FilePath after.log -Append

# 밤새 번역: 오류로 꺼져도 1분 뒤 다시 시작한다. 기록은 night.log
# 실행: powershell -ExecutionPolicy Bypass -File .\run_night.ps1
Set-Location $PSScriptRoot
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$OutputEncoding = [Text.Encoding]::UTF8
if (-not (Test-Path tmdb_key.txt)) {
    $s = Read-Host "TMDB API 키 (화면에 안 보임)" -AsSecureString
    $env:TMDB_API_KEY = [Net.NetworkCredential]::new('', $s).Password
}
Remove-Item done.flag -ErrorAction SilentlyContinue
for ($n = 1; $n -le 50; $n++) {
    python bulk.py run translategemma:12b --all 2>&1 | Tee-Object -FilePath night.log -Append
    if (Test-Path done.flag) { break }
    "$(Get-Date -Format 'HH:mm:ss') 멈춤, 1분 뒤 다시 시작 ($n)" | Tee-Object -FilePath night.log -Append
    Start-Sleep 60
}
python bulk.py status 2>&1 | Tee-Object -FilePath night.log -Append

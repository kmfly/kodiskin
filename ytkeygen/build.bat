@echo off
rem Kodi YouTube KeyGen - build exe (run from this folder)
cd /d "%~dp0"
python -m pip install -r requirements.txt
if errorlevel 1 goto fail
python -m PyInstaller --noconfirm --onefile --windowed --name PlexKM_YouTube_Key_Maker --collect-all customtkinter --collect-all playwright gui.py
if errorlevel 1 goto fail
echo.
echo Done: dist\PlexKM_YouTube_Key_Maker.exe
pause
exit /b 0
:fail
echo.
echo Build failed. Check the error above.
pause
exit /b 1

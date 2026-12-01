@echo off
setlocal
pushd "%~dp0"
if errorlevel 1 exit /b 1
where py >nul 2>nul
if errorlevel 1 goto use_python
py -3 -I -B -X utf8 "%~dp0windows_kontrol.py"
set "pilot_exit=%ERRORLEVEL%"
goto finished
:use_python
python -I -B -X utf8 "%~dp0windows_kontrol.py"
set "pilot_exit=%ERRORLEVEL%"
:finished
if "%pilot_exit%"=="0" (echo Kontrol basarili.) else (echo Kontrol basarisiz. KONTROL-SONUCU.json dosyasini inceleyin.)
popd
pause
exit /b %pilot_exit%

@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title AI War Room - Baslatici

set "PORT=8080"
set "CDP_PORT=9222"
set "URL=http://127.0.0.1:%PORT%"
set "PROFILE=%USERPROFILE%\AI_WarRoom_Chrome"

rem --- On kontroller ---
if not exist ".venv\Scripts\python.exe" (
    echo [HATA] .venv bulunamadi. Once sanal ortami kurun.
    goto fail
)
set "CHROME=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" set "CHROME=%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" set "CHROME=%LocalAppData%\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" (
    echo [HATA] Chrome bulunamadi.
    goto fail
)

rem --- 1) Port 8080 temizligi: yalnizca eski uvicorn kapatilir, baska uygulamaya dokunulmaz ---
echo [1/4] Port %PORT% kontrol ediliyor...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\free_port.ps1" -Port %PORT%
if errorlevel 1 (
    echo [HATA] Port %PORT% baska bir uygulama tarafindan kullaniliyor. Once onu kapatin.
    goto fail
)

rem --- 2) Izole Chrome profili + Gemini ve Claude sekmeleri ---
netstat -ano | findstr /R /C:"127.0.0.1:%CDP_PORT% .*LISTENING" >nul
if not errorlevel 1 goto chrome_running
echo [2/4] Chrome baslatiliyor: Gemini + Claude + ChatGPT sekmeleri...
rem Onceki oturumun sekmeleri geri yuklenip yeni sekmelerle ciftlenmesin: eski oturum dosyalari temizlenir.
rem (Yalniz Chrome kapaliyken; acik bir Chrome bu profili kullaniyorsa betik hicbir sey silmez. Giris bilgileri etkilenmez.)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\clean_chrome_sessions.ps1" -ProfileDir "%PROFILE%"
if errorlevel 2 echo [UYARI] Chrome bu profille arka planda calisiyor olabilir; eski sekmeler temizlenemedi. Gorev Yoneticisi'nden Chrome'u tamamen kapatip yeniden calistirin.
start "" "%CHROME%" --remote-debugging-port=%CDP_PORT% --remote-debugging-address=127.0.0.1 --user-data-dir="%PROFILE%" --disable-background-timer-throttling --disable-renderer-backgrounding --disable-session-crashed-bubble --hide-crash-restore-bubble --disable-background-mode "https://gemini.google.com/app" "https://claude.ai/new" "https://chatgpt.com"
goto chrome_done
:chrome_running
echo [2/4] Chrome zaten acik ^(CDP %CDP_PORT%^); yeniden baslatilmiyor, sekmeler tekrarlanmayacak.
:chrome_done

rem --- 3) Sunucu: ayri, kucultulmus pencerede (hata olursa pencere acik kalir) ---
echo [3/4] Sunucu baslatiliyor: 127.0.0.1:%PORT% ...
start "AI War Room Sunucu" /MIN cmd /k ".venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port %PORT%"

set /a TRIES=0
:waitloop
netstat -ano | findstr /R /C:"127.0.0.1:%PORT% .*LISTENING" >nul
if not errorlevel 1 goto ready
set /a TRIES+=1
if %TRIES% GEQ 30 goto timeout_fail
timeout /t 1 /nobreak >nul
goto waitloop

:ready
rem --- 4) Edge ile kontrol panelini ac ---
echo [4/4] Sunucu hazir. Kontrol paneli aciliyor: %URL%
reg query "HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe" >nul 2>&1
if errorlevel 1 goto default_browser
start "" msedge "%URL%"
goto done
:default_browser
echo Edge bulunamadi; varsayilan tarayici kullaniliyor.
start "" "%URL%"
:done
echo.
echo Hazir. Gemini ve Claude sekmelerinde oturum acik olmali. Bu pencere 5 sn sonra kapanir.
timeout /t 5 /nobreak >nul
exit /b 0

:timeout_fail
echo [HATA] Sunucu 30 sn icinde %PORT% portunda dinlemeye baslamadi. "AI War Room Sunucu" penceresindeki hataya bakin.
:fail
pause
exit /b 1

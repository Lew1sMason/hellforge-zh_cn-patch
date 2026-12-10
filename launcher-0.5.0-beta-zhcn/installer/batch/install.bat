@echo off
setlocal DisableDelayedExpansion
if "%~1"=="" goto usage
set "TARGET=%~f1"
set "MODE=install"
if /i "%~2"=="/uninstall" set "MODE=uninstall"
set "BACKUP=%~dp0backup"
set "PAYLOAD=%~dp0payload"
if not exist "%PAYLOAD%\app\" set "PAYLOAD=%~dp0."

if not exist "%TARGET%\app\app-build.json" goto usage
call :files check || goto failed
if /i "%MODE%"=="uninstall" goto uninstall
if not exist "%BACKUP%\app\launcher\" md "%BACKUP%\app\launcher"
if not exist "%BACKUP%\app\launcher\" goto failed
call :files save || goto failed
call :files install || goto failed
echo Install OK.
goto done

:uninstall
call :files restore || goto failed
echo Uninstall OK.
goto done

:files
call :%~1 app\launcher\HellForge.Launcher.dll c2aa27cd2d71d83bd16835430d94a2e6d3728efc3af5ab7e47d70b2e0df6b41d ee6596a8bff3e7f8eafb95ef97a77add9b7336c4ffee7df2a40a5ccc68802f4a || exit /b 1
call :%~1 app\launcher\HellForge.SteamDownload.dll 75d3155d9ac4ab6fe868f8de06729ce61dacd6b49e63071692f822e2d2846a24 c3e1ff72d77b8aaffc48b34a2cd999170648082f093b14a5b56b13e3337a51c8 || exit /b 1
call :%~1 app\profile-templates.json f6e8299e9276bf0c04992a1f00cbedf2a0d33ddcce484cb45ddeeb511e8cbfb3 3298c31bfb05cd47d7150fad30afb036323ed7445a0fcf46c694c1e7e7054f33 || exit /b 1
exit /b 0

:check
set "FILE=%TARGET%\%~1"
call :verify %~2 %~3 || exit /b 1
set "CURRENT=%HASH%"
if /i "%MODE%"=="install" (
    set "FILE=%PAYLOAD%\%~1"
    call :verify %~3 || exit /b 1
    if /i "%CURRENT%"=="%~2" if not exist "%BACKUP%\%~1" exit /b 0
)
set "FILE=%BACKUP%\%~1"
call :verify %~2
exit /b

:save
set "DST=%BACKUP%\%~1"
if exist "%DST%" (
    set "FILE=%DST%"
    call :verify %~2
    exit /b
)
set "SRC=%TARGET%\%~1"
call :put %~2 /-y
exit /b

:install
set "SRC=%PAYLOAD%\%~1"
set "WANTED=%~3"
goto apply

:restore
set "SRC=%BACKUP%\%~1"
set "WANTED=%~2"

:apply
set "DST=%TARGET%\%~1"
set "FILE=%DST%"
call :verify %~2 %~3 || exit /b 1
if /i "%HASH%"=="%WANTED%" exit /b 0
call :put %WANTED% /y
exit /b

:put
set "TMPFILE=%DST%.hfzh-%RANDOM%-%RANDOM%.tmp"
if exist "%TMPFILE%" exit /b 1
copy /b "%SRC%" "%TMPFILE%" >nul || goto write_failed
set "FILE=%TMPFILE%"
call :verify %~1 || goto write_failed
move %~2 "%TMPFILE%" "%DST%" <nul >nul || goto write_failed
set "FILE=%DST%"
call :verify %~1
exit /b

:verify
set "HASH="
for /f "skip=1 delims=" %%H in ('%SystemRoot%\System32\certutil.exe -hashfile "%FILE%" SHA256 2^>nul') do if not defined HASH set "HASH=%%H"
if /i "%HASH%"=="%~1" exit /b 0
if not "%~2"=="" if /i "%HASH%"=="%~2" exit /b 0
echo File missing, unreadable, or SHA-256 mismatch: "%FILE%"
exit /b 1

:write_failed
if exist "%TMPFILE%" del /q "%TMPFILE%" >nul
echo Could not write "%DST%"
exit /b 1

:usage
echo Close HellForge, then drag its installation folder onto this BAT.
echo 先关闭 HellForge，再把它的安装文件夹拖到本 BAT 上。
echo This patch is built for HellForge 0.5.0-beta (806685d8).
goto failed

:failed
echo Stopped. Keep the backup and check the message above.
pause
exit /b 1

:done
pause
exit /b 0

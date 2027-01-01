@echo off
rem Startet das Update von AmbiCam auf dem Raspberry Pi.
rem Aufruf: update-ambicam.cmd [Adresse]     ohne Angabe: ambicam.local
setlocal
set "PI_USER=ralf"
set "PI_HOST=%~1"
if not defined PI_HOST set "PI_HOST=ambicam.local"

echo AmbiCam-Update auf %PI_USER%@%PI_HOST% ...
ssh -t -o ConnectTimeout=10 %PI_USER%@%PI_HOST% "cd /opt/ambicam/camera && ./update.sh"
set "RC=%ERRORLEVEL%"

echo.
if "%RC%"=="0" (
    echo Update abgeschlossen.
) else if "%RC%"=="255" (
    echo Keine SSH-Verbindung zu %PI_HOST%.
    echo Wird der Name nicht gefunden, hilft die IP-Adresse: %~nx0 192.168.1.109
) else (
    echo Update fehlgeschlagen, Fehlercode %RC%. Die Ursache steht oben.
)
pause
exit /b %RC%

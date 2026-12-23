@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoLogo -NoProfile -STA -WindowStyle Hidden -ExecutionPolicy Bypass -File "%~dp0scripts\\bernardo-setup.ps1" -Launch
if errorlevel 1 (
  echo Bernardo encontrou um erro. Consulte o painel de diagnostico.
  pause
)
endlocal

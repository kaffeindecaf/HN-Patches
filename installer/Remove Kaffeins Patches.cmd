@echo off
setlocal
set "script=%~dp0Binaries\Win64\ue4ss\Mods\KaffeinsTitleMenu\Remove.ps1"
(
    "%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%script%"
    pause
    exit /b
)

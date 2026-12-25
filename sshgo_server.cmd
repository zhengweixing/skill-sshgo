@echo off
cd /d "%~dp0"
rem Set password via system/user environment variable SSHD_LITE_PASSWORD (recommended),
rem or uncomment the next line for a local-only fallback (do not commit real passwords):
rem set "SSHD_LITE_PASSWORD=change-me"

echo Starting sshd_lite on 127.0.0.1:2222 ...
sshd_lite.exe --bind 127.0.0.1 --port 2222
pause

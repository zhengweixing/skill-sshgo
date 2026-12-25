@echo off
cd /d "%~dp0"
rem Settings come from the [server] section of sshgo.conf (bind, port, user, password, ...).
rem Set the password in [server] password, or leave it empty and use authorized_keys.

echo Starting sshd_lite (direct mode) ...
python scripts\sshd_lite.py --direct --config sshgo.conf
pause

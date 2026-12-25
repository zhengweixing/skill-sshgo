@echo off
cd /d "%~dp0"
call scripts\pyenv.cmd
if errorlevel 1 (
    pause
    exit /b 1
)
rem Reverse mode: client dials out to the relay, no port mapping needed.
rem Auth is by client_id + token only (no SSH password).
rem Settings come from the [client] section of sshgo.conf next to this script.

if not exist sshgo.conf (
    echo sshgo.conf not found. Copy sshgo.conf.example to sshgo.conf, then fill in [client].
    pause
    exit /b 1
)
echo Starting sshd_lite reverse mode using sshgo.conf ...
%PYEXE% scripts\sshd_lite.py --config sshgo.conf
pause

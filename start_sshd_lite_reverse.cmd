@echo off
cd /d "%~dp0"
rem Reverse mode: client dials out to the relay, no port mapping needed.
rem Auth is by client_id + token only (no SSH password).
rem Put the token in a config file next to this script, or set SSHGO_RELAY_TOKEN.

if exist relay.conf (
    echo Starting sshd_lite reverse mode using relay.conf ...
    sshd_lite.exe --config relay.conf
) else (
    rem Fallback: pass values directly. Change these three lines for your deployment.
    set "SSHGO_RELAY_TOKEN=CHANGE_ME"
    echo Starting sshd_lite reverse mode to 1.2.3.4:7000 as customer-win-01 ...
    sshd_lite.exe --connect 1.2.3.4:7000 --client-id customer-win-01
)
pause

@echo off
rem Called by sshgo_*.cmd. Ensures Python 3 and paramiko are available; installs paramiko if missing.
where python >nul 2>nul
if errorlevel 1 (
    echo Python not found. Install Python 3 first: https://www.python.org/downloads/
    exit /b 1
)
python -c "import paramiko" >nul 2>nul
if errorlevel 1 (
    echo paramiko not found, installing ...
    python -m pip install paramiko
    if errorlevel 1 (
        echo pip install paramiko failed.
        exit /b 1
    )
)
exit /b 0

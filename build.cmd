@echo off
setlocal
cd /d "%~dp0"
rem Optional: build a standalone sshd_lite.exe (target machine needs no Python).
rem Must be run on Windows.

echo [1/3] Checking Python and paramiko...
call scripts\pyenv.cmd
if errorlevel 1 (
    pause
    exit /b 1
)

echo [2/3] Installing build dep (pyinstaller)...
%PYEXE% -m pip install pyinstaller
if errorlevel 1 (
    echo Failed to install pyinstaller.
    pause
    exit /b 1
)

echo [3/3] Building sshd_lite.exe ...
%PYEXE% -m PyInstaller --onefile --console --name sshd_lite --clean scripts\sshd_lite.py
if errorlevel 1 (
    echo Build failed.
    pause
    exit /b 1
)

echo.
echo Done: dist\sshd_lite.exe
echo To run without Python, edit sshgo_server.cmd / sshgo_client.cmd to call dist\sshd_lite.exe instead of "%PYEXE% scripts\sshd_lite.py".
pause

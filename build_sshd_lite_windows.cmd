@echo off
setlocal
cd /d "%~dp0"

echo [1/3] Checking Python...
where python >nul 2>nul
if errorlevel 1 (
    echo Python not found. Install Python 3 first: https://www.python.org/downloads/
    pause
    exit /b 1
)

echo [2/3] Installing build deps (paramiko, pyinstaller)...
python -m pip install --upgrade pip
python -m pip install paramiko pyinstaller
if errorlevel 1 (
    echo Failed to install dependencies.
    pause
    exit /b 1
)

echo [3/3] Building sshd_lite.exe ...
python -m PyInstaller --onefile --console --name sshd_lite --clean sshd_lite.py
if errorlevel 1 (
    echo Build failed.
    pause
    exit /b 1
)

echo.
echo Done: dist\sshd_lite.exe
echo Copy dist\sshd_lite.exe and start_sshd_lite_windows.cmd to the target folder, then run start_sshd_lite_windows.cmd.
pause

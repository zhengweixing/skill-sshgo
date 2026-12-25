@echo off
rem Called by sshgo_*.cmd and build.cmd.
rem Finds a working Python 3.8+ (tries "py -3", python, python3), sets PYEXE,
rem and installs paramiko if it is missing.
rem A bare python.exe from the Microsoft Store (WindowsApps) is only a stub when Python
rem is not installed; running it fails, so it is skipped by the test below.
set "PYEXE="
for %%C in ("py -3" python python3) do (
    if not defined PYEXE (
        %%~C -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>nul && set "PYEXE=%%~C"
    )
)
if not defined PYEXE (
    echo Python 3.8+ not found.
    echo Install it with:  winget install Python.Python.3.12
    echo or download:      https://www.python.org/downloads/
    echo Tick "Add python.exe to PATH" in the installer, then run this script again.
    exit /b 1
)
%PYEXE% -c "import paramiko" >nul 2>nul
if errorlevel 1 (
    echo paramiko not found, installing ...
    %PYEXE% -m pip install paramiko
    if errorlevel 1 (
        echo pip install paramiko failed.
        exit /b 1
    )
)
exit /b 0

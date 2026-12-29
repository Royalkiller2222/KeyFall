@echo off
title KeyFall
color 0B
cd /d "%~dp0"

echo.
echo  KeyFall
echo.

REM Find Python 3.12 or 3.11
REM (errorlevel is tested with "if errorlevel" because %errorlevel% inside a ( ) block
REM  is read before the block runs, which made the 3.11 fallback unreachable)
set "PYEXE="
py -3.12 --version >nul 2>&1
if not errorlevel 1 set "PYEXE=py -3.12"

if not defined PYEXE (
    py -3.11 --version >nul 2>&1
    if not errorlevel 1 set "PYEXE=py -3.11"
)
if not defined PYEXE (
    echo  No Python found. Install Python 3.12 from python.org
    pause
    exit /b 1
)

echo  Using: & %PYEXE% --version
echo.

REM Delete venv if one exists from old installs
if exist "venv\" rmdir /s /q venv

REM Install packages on the first run and whenever requirements.txt has changed since:
REM .packages_installed is a copy of the list that was installed
fc requirements.txt .packages_installed >nul 2>&1
if errorlevel 1 (
    if exist ".packages_installed" ( echo  Updating packages... ) else ( echo  First run - installing packages... )
    %PYEXE% -m pip install --user --quiet -r requirements.txt --only-binary=:all: --disable-pip-version-check
    if errorlevel 1 (
        if not exist ".packages_installed" (
            echo  Package install failed - check your internet connection and try again.
            pause
            exit /b 1
        )
        echo  Could not update them - starting with the ones that are installed.
    ) else (
        copy /y requirements.txt .packages_installed >nul
        echo  Packages installed.
    )
    echo.
)

if not exist "songs\" mkdir songs

REM Download soundfont only if missing
set RUN_SETUP=0
if not exist "fluidsynth\.setup_done" set RUN_SETUP=1
if not exist "fluidsynth\pianos\piano.sf2" set RUN_SETUP=1
if not exist "lib\fluidsynth\VERSION.txt" set RUN_SETUP=1

if "%RUN_SETUP%"=="1" (
    echo  Downloading soundfont and FluidSynth ^(first run only^)...
    %PYEXE% setup_audio.py
    echo.
)

echo  Starting...
echo.
%PYEXE% main.py

echo.
REM (the log is written on every run: show it only when it holds a crash)
if exist "keyfall_crash.txt" (
    findstr /b /c:"CRASH:" keyfall_crash.txt >nul && (
        echo  CRASH LOG:
        type keyfall_crash.txt
    )
)
echo.
echo  Press any key to close.
pause >nul
REM To force package reinstall: delete .packages_installed
REM To force soundfont redownload: delete fluidsynth\.setup_done

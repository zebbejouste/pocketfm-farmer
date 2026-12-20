@echo off
setlocal enableextensions
cd /d "%~dp0"

echo === PocketFMFarmer Windows build ===
echo.

python --version >nul 2>&1
if errorlevel 1 (
  echo [err] Python not found. Install it from https://www.python.org/downloads/
  echo       and TICK "Add python.exe to PATH" during the install.
  exit /b 1
)

echo [1/4] Installing PyInstaller ...
python -m pip install --upgrade pyinstaller || goto :err

if exist adb\adb.exe goto :skip_adb
echo [2/4] Downloading Android platform-tools (adb) ...
curl -L -o platform-tools.zip https://dl.google.com/android/repository/platform-tools-latest-windows.zip || goto :err
powershell -NoProfile -Command "Expand-Archive -Force platform-tools.zip pt" || goto :err
mkdir adb 2>nul
copy /y pt\platform-tools\adb.exe adb\ >nul || goto :err
copy /y pt\platform-tools\*.dll adb\ >nul 2>&1
rmdir /s /q pt 2>nul
del /q platform-tools.zip 2>nul
:skip_adb

echo [3/4] Building exe ...
python -m PyInstaller --noconfirm --clean PocketFMFarmer.spec || goto :err

echo [4/4] Done.
echo.
echo   exe:  dist\PocketFMFarmer.exe
echo   Copy it to the farming PC and double-click it (see WINDOWS.md).
exit /b 0

:err
echo.
echo Build FAILED - see the messages above.
exit /b 1
@echo off
setlocal enableextensions
cd /d "%~dp0"

echo === PocketFMFarmer Windows build ===
echo Folder: %CD%
echo.

rem Find a working Python: prefer "python", fall back to the "py" launcher.
rem (On some machines the Microsoft Store alias shadows "python".)
set "PYCMD="
python --version >nul 2>&1 && set "PYCMD=python"
if not defined PYCMD (
  py -3 --version >nul 2>&1 && set "PYCMD=py -3"
)
if not defined PYCMD (
  echo [err] No usable Python found on this computer.
  echo.
  echo   Fix A: install Python from https://www.python.org/downloads/ and
  echo          TICK "Add python.exe to PATH" on the first install screen.
  echo   Fix B: if the "py" launcher works but "python" opens the Store:
  echo          Settings - Apps - Advanced app settings - App execution
  echo          aliases - turn OFF the "python.exe" / "python3.exe" entries.
  echo.
  pause
  exit /b 1
)
for /f "delims=" %%v in ('%PYCMD% --version 2^>^&1') do echo Python: %%v
echo Using: %PYCMD%

echo.
echo [1/4] Installing PyInstaller and uiautomator2 ...
%PYCMD% -m pip install --upgrade pyinstaller -r requirements.txt || goto :err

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
%PYCMD% -m PyInstaller --noconfirm --clean PocketFMFarmer.spec || goto :err

if not exist dist\PocketFMFarmer.exe (
  echo [err] PyInstaller finished but dist\PocketFMFarmer.exe is missing.
  pause
  exit /b 1
)

echo [4/4] Done.
echo.
echo   exe:  %CD%\dist\PocketFMFarmer.exe
echo   Copy it to the farming PC and double-click it (see WINDOWS.md).
pause
exit /b 0

:err
echo.
echo Build FAILED - the error is in the messages above.
pause
exit /b 1
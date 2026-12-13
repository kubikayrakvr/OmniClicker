@echo off
REM Builds OmniClicker from the .py source files.
REM   build_exe.bat            -> fast-starting app in the OmniClicker\ folder (recommended)
REM   build_exe.bat portable   -> single OmniClicker-portable.exe (one file, ~10 s start-up)
REM Your macros, images, profiles and settings inside OmniClicker\ are kept.
setlocal
cd /d "%~dp0"
set BUILD=%TEMP%\omniclicker_build
python -m pip install --upgrade pynput pillow pystray numpy opencv-python-headless pyinstaller || goto :fail

if /i "%1"=="portable" (
    set OC_ONEFILE=1
    python -m PyInstaller --noconfirm --workpath "%BUILD%\work1" --distpath "%BUILD%\dist1" OmniClicker.spec || goto :fail
    copy /y "%BUILD%\dist1\OmniClicker.exe" "%~dp0OmniClicker-portable.exe" >nul || goto :fail
    echo Done: %~dp0OmniClicker-portable.exe
) else (
    set OC_ONEFILE=0
    python -m PyInstaller --noconfirm --workpath "%BUILD%\work" --distpath "%BUILD%\dist" OmniClicker.spec || goto :fail
    robocopy "%BUILD%\dist\OmniClicker" "%~dp0OmniClicker" /E /NFL /NDL /NJH /NJS /NP >nul
    if errorlevel 8 goto :fail
    echo Done: %~dp0OmniClicker\OmniClicker.exe
)
if not "%NOPAUSE%"=="1" pause
exit /b 0

:fail
echo BUILD FAILED
if not "%NOPAUSE%"=="1" pause
exit /b 1

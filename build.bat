@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    where py >nul 2>nul
    if not errorlevel 1 (
        py -3 -m venv .venv
    ) else (
        python -m venv .venv
    )
    if errorlevel 1 goto :failed
)
".venv\Scripts\python.exe" -c "import sys; assert sys.platform == 'win32' and sys.maxsize > 2**32, 'Use 64-bit Windows Python'; assert (3, 10) <= sys.version_info[:2] <= (3, 14), 'Use Python 3.10 through 3.14'"
if errorlevel 1 goto :failed
".venv\Scripts\python.exe" -m pip install -r requirements-dev.txt
if errorlevel 1 goto :failed
".venv\Scripts\python.exe" scripts\prepare_runtime.py
if errorlevel 1 goto :failed
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean video_trimmer.spec
if errorlevel 1 goto :failed
".venv\Scripts\python.exe" scripts\verify_bundle.py
if errorlevel 1 goto :failed
".venv\Scripts\python.exe" scripts\package_release.py
if errorlevel 1 goto :failed
echo.
echo Built dist\Shortformatic\Shortformatic.exe
echo Portable archive: dist\Shortformatic-win64.zip
echo Distribute the ENTIRE Shortformatic folder, including _internal and third-party notices.
exit /b 0
:failed
echo.
echo Build failed. Read the error above. Install 64-bit Python 3.10-3.14 and rerun build.bat.
exit /b 1

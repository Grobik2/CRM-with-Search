@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
py -3 -c "import sys;sys.exit(sys.version_info < (3,11))" >nul 2>&1
if not errorlevel 1 (
    py -3 update_crm.py --window
) else (
    python -c "import sys;sys.exit(sys.version_info < (3,11))" >nul 2>&1
    if errorlevel 1 (
        echo Install Python 3.11 or newer from python.org, then try again.
        pause
        popd
        exit /b 1
    )
    python update_crm.py --window
)
pause
popd

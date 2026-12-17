@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo ======================================================================
echo   LanChat build script: .venv + dependencies + syntax + smoke tests
echo ======================================================================

set "PY_CMD="
where py >nul 2>nul
if not errorlevel 1 set "PY_CMD=py -3"
if not defined PY_CMD (
  where python >nul 2>nul
  if not errorlevel 1 set "PY_CMD=python"
)
if not defined PY_CMD (
  echo [ERROR] Python not found. Install Python 3.10+ and enable "Add to PATH".
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo [1/4] Creating virtual environment .venv ...
  %PY_CMD% -m venv .venv
  if errorlevel 1 goto :fail
) else (
  echo [1/4] Reusing existing virtual environment .venv
)

set "VPY=.venv\Scripts\python.exe"

echo [2/4] Installing runtime, test and build dependencies ...
echo       Tip: set PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/ if pip is slow
"%VPY%" -m pip install --disable-pip-version-check -r requirements-build.txt -r requirements-dev.txt
if errorlevel 1 goto :fail

echo [3/4] Syntax check ...
"%VPY%" -m py_compile server.py packaging\build_exe.py packaging\make_icon.py tests\test_smoke.py
if errorlevel 1 goto :fail

echo [4/4] Running end-to-end smoke tests ...
"%VPY%" tests\test_smoke.py
if errorlevel 1 goto :fail

echo.
echo [Done] Build checks passed. Run package.bat next to build dist\LanChat.exe.
exit /b 0

:fail
echo.
echo [FAILED] Build checks failed. See the log above.
exit /b 1

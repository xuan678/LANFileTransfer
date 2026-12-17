@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo ======================================================================
echo   LanChat package script: build dist\LanChat.exe
echo   Arguments are passed to packaging\build_exe.py, for example:
echo     package.bat --onedir        folder mode (faster startup)
echo     package.bat --clean         clean caches and rebuild
echo     package.bat --skip-tests    skip source smoke tests
echo ======================================================================

if not exist ".venv\Scripts\python.exe" (
  echo [1/2] Virtual environment not found, running build.bat first ...
  call build.bat
  if errorlevel 1 exit /b 1
)

".venv\Scripts\python.exe" packaging\build_exe.py %*
if errorlevel 1 (
  echo.
  echo [FAILED] Packaging failed. See the log above.
  exit /b 1
)
exit /b 0

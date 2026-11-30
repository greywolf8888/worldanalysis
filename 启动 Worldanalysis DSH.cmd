@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
set "DSH_PYTHON=%SystemDrive%\Python314\python.exe"
if not exist "%DSH_PYTHON%" set "DSH_PYTHON=python.exe"
"%DSH_PYTHON%" -B -E -X utf8 "_tools\launch_worldanalysis_dsh.py"
set "DSH_LAUNCH_EXIT=%errorlevel%"
if "%DSH_LAUNCH_EXIT%"=="1" pause
exit /b %DSH_LAUNCH_EXIT%

@echo off
rem Start ED Slipstream. Options are passed through, e.g. run.bat --journal-dir "D:\Elite Dangerous"
cd /d "%~dp0"
where py 1>NUL 2>NUL
if %errorlevel%==0 (
  py -3 -m edslipstream %*
) else (
  python -m edslipstream %*
)
if errorlevel 1 pause

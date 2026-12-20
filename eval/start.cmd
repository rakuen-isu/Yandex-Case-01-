@echo off
setlocal
where py >nul 2>nul
if errorlevel 1 (
    python -X utf8 -u "%~dp0run_batch.py" %*
) else (
    py -X utf8 -u "%~dp0run_batch.py" %*
)
set "code=%errorlevel%"
if "%~1"=="" pause
exit /b %code%

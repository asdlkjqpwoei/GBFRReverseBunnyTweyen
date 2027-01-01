@echo off
setlocal EnableExtensions DisableDelayedExpansion
if defined GBFR_PYTHON goto explicit
call "%~dp0find_blender.bat"
if errorlevel 1 goto fallback
for %%E in ("%BlenderExecutable%") do for /d %%D in ("%%~dpE*.*") do (
    if exist "%%~fD\python\bin\python.exe" set "GBFR_PYTHON=%%~fD\python\bin\python.exe"
)
if defined GBFR_PYTHON goto explicit

:fallback
where.exe uv.exe >nul 2>&1
if not errorlevel 1 goto useuv
where.exe py.exe >nul 2>&1
if not errorlevel 1 goto usepy
python.exe -I -X utf8 -B "%~dp0harness.py" %*
exit /b %errorlevel%

:useuv
set "RUST_LOG="
uv.exe run --quiet --offline --no-project --no-python-downloads --python ">=3.11" python -I -X utf8 -B "%~dp0harness.py" %*
exit /b %errorlevel%

:usepy
py.exe -3 -I -X utf8 -B "%~dp0harness.py" %*
exit /b %errorlevel%

:explicit
"%GBFR_PYTHON%" -I -X utf8 -B "%~dp0harness.py" %*
exit /b %errorlevel%

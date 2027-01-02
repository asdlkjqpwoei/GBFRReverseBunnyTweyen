@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
call .\build.bat -Mode Release -SelfTest -Integrated
set "rc=%errorlevel%"
if "%rc%"=="0" (
    echo Release packages verified in "%CD%\dist\Reloaded"
) else (
    >&2 echo Release failed. See the errors above.
)
popd
exit /b %rc%

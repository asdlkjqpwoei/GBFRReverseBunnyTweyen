@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0.." || exit /b 1
set "Mode=Release"
if /i "%~1"=="Debug" set "Mode=Debug"
if not "%~1"=="" if /i not "%~1"=="%Mode%" goto invalid
if not defined GBFR_PYTHON set "GBFR_PYTHON=python.exe"
if /i "%VSCMD_ARG_TGT_ARCH%"=="x64" goto compile
set "ToolRoot="
for /f "usebackq delims=" %%I in (`"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "ToolRoot=%%I"
if not defined ToolRoot goto invalid
call "%ToolRoot%\VC\Auxiliary\Build\vcvars64.bat" >nul
if errorlevel 1 goto failed
:compile
set "Output=out\plugin\%Mode%"
"%GBFR_PYTHON%" -I -B -X utf8 plugin\package.py prepare %Mode%
if errorlevel 1 goto failed
set "Flags=/O2 /MT /DNDEBUG"
if /i "%Mode%"=="Debug" set "Flags=/Od /MTd /D_DEBUG"
cl.exe /nologo /std:c++17 /permissive- /utf-8 /W4 /EHsc /LD %Flags% /external:W0 /external:Itools\vendor\reshade /I"%Output%" /Fo"%Output%\Addon.obj" plugin\Addon.cpp /link /INCREMENTAL:NO /Brepro /OUT:"%Output%\GBFRFabricLighting.addon64" /IMPLIB:"%Output%\Lighting.lib" user32.lib
if errorlevel 1 goto failed
dumpbin.exe /nologo /headers /exports /dependents "%Output%\GBFRFabricLighting.addon64" > "%Output%\inspect.log"
if errorlevel 1 goto failed
cl.exe /nologo /std:c++17 /permissive- /utf-8 /W4 /WX /EHsc /O2 /MT /external:W0 /external:Itools\vendor\reshade /Fo"%Output%\TestHost.obj" /Fe"%Output%\TestHost.exe" plugin\TestHost.cpp /link /INCREMENTAL:NO /IMPLIB:"%Output%\TestHost.lib"
if errorlevel 1 goto failed
"%Output%\TestHost.exe" "%CD%\%Output%\GBFRFabricLighting.addon64" > "%Output%\host.log"
if errorlevel 1 goto failed
"%GBFR_PYTHON%" -I -B -X utf8 plugin\package.py verify %Mode%
:failed
set "Result=%ERRORLEVEL%"
popd
exit /b %Result%
:invalid
echo Use build.bat [Debug^|Release] with Visual Studio C++ x64 and a Windows SDK. 1>&2
popd
exit /b 2

@echo off
setlocal EnableExtensions DisableDelayedExpansion
if /i not "%~1"=="Debug" if /i not "%~1"=="Release" goto invalid
if "%~3"=="" goto invalid
if not "%~6"=="" goto invalid
set "Mode=Release"
if /i "%~1"=="Debug" set "Mode=Debug"
set "Runtime=%~f2"
set "First=%~f3"
set "Second=%~f4"
set "Third=%~f5"
pushd "%~dp0.." || exit /b 1
if not defined GBFR_PYTHON set "GBFR_PYTHON=python.exe"
if /i "%VSCMD_ARG_TGT_ARCH%"=="x64" goto compile
set "ToolRoot="
for /f "usebackq delims=" %%I in (`"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "ToolRoot=%%I"
if not defined ToolRoot goto failedtools
call "%ToolRoot%\VC\Auxiliary\Build\vcvars64.bat" >nul
if errorlevel 1 goto failed
:compile
call plugin\build.bat %Mode%
if errorlevel 1 goto failed
set "Output=out\plugin\%Mode%\Reloaded"
"%GBFR_PYTHON%" -I -B -X utf8 plugin\reloaded.py prepare %Mode% "%Runtime%"
if errorlevel 1 goto failed
set "Flags=/O2 /MT /DNDEBUG"
if "%Mode%"=="Debug" set "Flags=/Od /MTd /D_DEBUG"
set "Common=/nologo /std:c++17 /permissive- /utf-8 /W4 /WX /EHsc /external:W0 /external:Itools\vendor\reshade"
cl.exe %Common% /LD %Flags% /I"%Output%" /Fo"%Output%\Reloaded.obj" plugin\Reloaded.cpp /link /INCREMENTAL:NO /Brepro /OUT:"%Output%\GBFRFabricLoader.dll" /IMPLIB:"%Output%\Loader.lib" bcrypt.lib
if errorlevel 1 goto failed
dumpbin.exe /nologo /headers /exports /dependents "%Output%\GBFRFabricLoader.dll" > "%Output%\inspect.log"
if errorlevel 1 goto failed
cl.exe %Common% /O2 /MT /Fo"%Output%\CheckReloaded.obj" /Fe"%Output%\CheckReloaded.exe" plugin\CheckReloaded.cpp /link /INCREMENTAL:NO d3d11.lib
if errorlevel 1 goto failed
"%GBFR_PYTHON%" -I -B -X utf8 plugin\reloaded.py verify %Mode% "%Runtime%" "%First%" "%Second%" "%Third%"
:failed
set "Result=%ERRORLEVEL%"
popd
exit /b %Result%
:failedtools
popd
:invalid
echo Use reloaded.bat Debug^|Release "ReShade x64 full binary" "model.zip" ["model2.zip"] ["model3.zip"] with Visual Studio C++ x64. 1>&2
exit /b 2

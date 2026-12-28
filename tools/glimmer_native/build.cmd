@echo off
setlocal
rem Run inside an x64 MSVC developer command prompt with rustc on PATH.
if "%~1"=="" (
  echo Usage: build.cmd EMPTY_OUTPUT_DIRECTORY
  exit /b 2
)
if not exist "%~f1\" mkdir "%~f1"
if not exist "%~f1\" exit /b 2
pushd "%~f1" || exit /b 2
if exist "glimmer_vnni.dll" (
  echo Choose a new output directory; the DLL already exists.
  popd
  exit /b 2
)
rustc --edition 2021 --crate-type lib --emit=obj=inner.obj -C panic=abort -C opt-level=3 -C target-feature=+avx2,+avxvnni "%~dp0inner.rs"
if errorlevel 1 goto failed
cl /nologo /O2 /arch:AVX2 /fp:precise /openmp /LD /MD "%~dp0vnni.cpp" inner.obj /link /out:glimmer_vnni.dll
if errorlevel 1 goto failed
echo Built: "%CD%\glimmer_vnni.dll"
popd
exit /b 0
:failed
popd
exit /b 1

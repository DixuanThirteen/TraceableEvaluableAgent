@echo off
setlocal
pushd "%~dp0..\crates\desktop" || exit /b 1
node --env-file-if-exists=../../.env ../../web/node_modules/@tauri-apps/cli/tauri.js dev
set "result=%errorlevel%"
popd
if not "%result%"=="0" pause
exit /b %result%

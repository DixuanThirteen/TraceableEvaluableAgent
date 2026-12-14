@echo off
setlocal
rem Resolve paths relative to this script, including when launched from Explorer.
pushd "%~dp0..\crates\desktop" || exit /b 1
node --env-file-if-exists=../../.env ../../web/node_modules/@tauri-apps/cli/tauri.js dev
rem Preserve Tauri's exit code across popd and the optional pause.
set "result=%errorlevel%"
popd
if not "%result%"=="0" pause
exit /b %result%

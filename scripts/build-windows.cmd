@echo off
setlocal
pushd "%~dp0.." || exit /b 1
rem Use dedicated build directories. Do not load .env or package the developer's database.
set "CARGO_TARGET_DIR=%CD%\target"
set "BUILD_DIR=%CARGO_TARGET_DIR%\packaging"
set "UV_PROJECT_ENVIRONMENT=%BUILD_DIR%\venv"
set "PYINSTALLER_CONFIG_DIR=%BUILD_DIR%\cache"
if not exist web\node_modules\@tauri-apps\cli\tauri.js (
    call npm.cmd --prefix web ci || goto fail
)
uv sync --project app --locked --python 3.14 --no-dev --group packaging || goto fail
"%UV_PROJECT_ENVIRONMENT%\Scripts\python.exe" -I -m PyInstaller ^
    --noconfirm --onedir --noupx --name traceable-agent --log-level WARN ^
    --specpath "%BUILD_DIR%" --workpath "%BUILD_DIR%\work" --distpath "%BUILD_DIR%\dist" ^
    --hidden-import anyio._backends._asyncio --copy-metadata langgraph --copy-metadata langchain-core --copy-metadata langsmith --copy-metadata mcp --copy-metadata traceable-agent --collect-data tzdata ^
    --icon "%CD%\crates\desktop\icons\icon.ico" scripts\desktop_entry.py || goto fail
cargo build --release --locked -p traceable-mcp-server || goto fail
cd crates\desktop || goto fail
node ..\..\web\node_modules\@tauri-apps\cli\tauri.js build --ci --config tauri.installer.conf.json -- --locked || goto fail
popd
exit /b 0

:fail
popd
exit /b 1

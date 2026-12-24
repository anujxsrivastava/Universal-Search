$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
python -m pip install -r requirements-desktop.txt
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed" }
python -m PyInstaller --noconfirm --clean --onedir --windowed --name UniversalSearch --add-data "static;static" --collect-all webview --collect-all pystray --collect-all pypdfium2 --collect-all pypdfium2_raw --collect-all rapidocr --collect-all onnxruntime --collect-all tokenizers --collect-all pillow_heif --hidden-import watchdog.observers.winapi desktop/launcher.py
if ($LASTEXITCODE -ne 0) { throw "Desktop packaging failed" }

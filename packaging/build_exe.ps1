# Build the desktop app into dist\EPUB a Audiolibro\ (run from anywhere).
#   .\packaging\build_exe.ps1                      # FFmpeg from PATH
#   .\packaging\build_exe.ps1 -FFmpeg C:\x\ffmpeg.exe
param([string]$FFmpeg = "")

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root "venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

if ($FFmpeg) { $env:ETA_FFMPEG = $FFmpeg }

& $python -m pip install --quiet "pyinstaller>=6.10" "sv-ttk>=2.6"
& $python -m PyInstaller --noconfirm --clean `
    --distpath (Join-Path $root "dist") `
    --workpath (Join-Path $root "build") `
    (Join-Path $PSScriptRoot "epub_a_audiolibro.spec")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

$app = Join-Path $root "dist\EPUB a Audiolibro"
$size = (Get-ChildItem $app -Recurse | Measure-Object Length -Sum).Sum / 1MB
Write-Host ("Listo: {0}  ({1:N0} MB)" -f $app, $size)

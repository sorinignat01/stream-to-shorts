# Sets up Stream to Shorts on Windows: Python environment, app dependencies, interface build.
# Usage (PowerShell, from the project folder):
#   powershell -ExecutionPolicy Bypass -File scripts\setup-win.ps1
#   then:  cd app ; npm run dev
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # the Invoke-WebRequest progress bar makes downloads 10 times slower
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Need($cmd, $hint) {
  if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) { Write-Host "$cmd is missing. $hint" -ForegroundColor Red; exit 1 }
}
# a failing native command (pip, npm) does not stop PowerShell by itself: check $LASTEXITCODE
function Check($what) { if ($LASTEXITCODE -ne 0) { Write-Host "ERROR: $what failed (code $LASTEXITCODE)" -ForegroundColor Red; exit 1 } }
function Fetch($url, $dest, $minBytes) {
  if (Test-Path $dest) { return }
  $part = "$dest.part"
  Invoke-WebRequest -Uri $url -OutFile $part
  if ((Get-Item $part).Length -lt $minBytes) { Remove-Item $part; Write-Host "ERROR: incomplete download of $url" -ForegroundColor Red; exit 1 }
  Move-Item $part $dest
}
Need ffmpeg "Install it with: winget install Gyan.FFmpeg  (then reopen PowerShell)"
Need node   "Install it with: winget install OpenJS.NodeJS.LTS"
Need claude "Install Claude Code: https://claude.com/claude-code"

# Python 3.12 (or 3.13) through the py launcher
$py = $null
foreach ($v in @("3.12", "3.13")) { try { & py "-$v" --version *> $null; if ($LASTEXITCODE -eq 0) { $py = $v; break } } catch {} }
if (-not $py) { Write-Host "Python 3.12 is needed: winget install Python.Python.3.12" -ForegroundColor Red; exit 1 }

Write-Host "==> Python environment (.venv) with Python $py"
if (-not (Test-Path .venv)) { & py "-$py" -m venv .venv; Check "creating .venv" }
& .venv\Scripts\python.exe -m pip install -q --upgrade pip; Check "updating pip"
& .venv\Scripts\python.exe -m pip install -q -r requirements.txt; Check "installing the Python dependencies"

Write-Host "==> Narrator voice (Kokoro model, ~340 MB, only the first time)"
$models = Join-Path $Root "engine\models"
New-Item -ItemType Directory -Force -Path $models | Out-Null
$base = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
foreach ($f in @("kokoro-v1.0.onnx", "voices-v1.0.bin")) {
  $dest = Join-Path $models $f
  Fetch "$base/$f" $dest 1000000
}

Write-Host "==> Streamer cutout (Robust Video Matting, ~15 MB)"
$rvm = Join-Path $models "rvm_mobilenetv3_fp32.onnx"
Fetch "https://github.com/PeterL1n/RobustVideoMatting/releases/download/v1.0.0/rvm_mobilenetv3_fp32.onnx" $rvm 1000000

Write-Host "==> Interface (Electron + React)"
Set-Location app
npm install --no-audit --no-fund; Check "npm install"
npm run build; Check "interface build"
Set-Location $Root

Write-Host "==> Final check"
& .venv\Scripts\python.exe -c "import sys; sys.path.insert(0, 'engine'); import editor, detect, live, numpy, PIL, streamlink; print('engine ok')"; Check "engine import"
& ffprobe -version *> $null; Check "ffprobe"
& claude --version *> $null; Check "claude"

Write-Host ""
Write-Host "Done. Start the app with:  cd app ; npm run dev" -ForegroundColor Green

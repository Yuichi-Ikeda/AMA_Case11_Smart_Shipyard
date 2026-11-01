<#
.SYNOPSIS
  Prepares the narrated demo-video toolkit: Python environment (uv), ffmpeg and a browser.

.DESCRIPTION
  Everything is installed inside this folder and is gitignored:
    .venv\            Python 3.13 environment with the pinned requirements.txt (Playwright, edge-tts)
    tools\uv\         uv, only when it is not already on PATH
    tools\ffmpeg\     ffmpeg/ffprobe (BtbN GPL build for win64 or winarm64), only when not on PATH
  Recording uses the installed Microsoft Edge (Playwright channel "msedge"). Without Edge, the
  script installs Playwright's Chromium; pass -Channel chromium to make-video.ps1 in that case.

.EXAMPLE
  .\.github\demo-video\setup.ps1
#>
[CmdletBinding()]
param(
  # Python package index; defaults to UV_DEFAULT_INDEX/UV_INDEX_URL, PIP_INDEX_URL, pip.ini, then PyPI.
  [string]$IndexUrl,
  [switch]$ForceFfmpeg
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$root = $PSScriptRoot
$tools = Join-Path $root 'tools'
New-Item -ItemType Directory -Force -Path $tools | Out-Null

function Write-Step([string]$text) { Write-Host "==> $text" -ForegroundColor Cyan }

# Native tools write progress to stderr; with 'Stop', Windows PowerShell 5.1 would turn that into
# terminating errors whenever the caller redirects stderr. Run them with 'Continue' and check the exit code.
function Invoke-Native([string]$what, [scriptblock]$block) {
  $previous = $ErrorActionPreference
  $ErrorActionPreference = 'Continue'
  try { & $block 2>&1 | ForEach-Object { Write-Host "$_" } } finally { $ErrorActionPreference = $previous }
  if ($LASTEXITCODE -ne 0) { throw "$what failed (exit code $LASTEXITCODE)." }
}

# 1. uv ------------------------------------------------------------------------------------------
Write-Step 'uv'
$uvCommand = Get-Command uv -ErrorAction SilentlyContinue
if ($uvCommand) {
  $uv = $uvCommand.Source
} else {
  $uvDir = Join-Path $tools 'uv'
  $uv = Join-Path $uvDir 'uv.exe'
  if (-not (Test-Path $uv)) {
    Write-Host "Installing uv into $uvDir"
    $env:UV_INSTALL_DIR = $uvDir
    $env:UV_NO_MODIFY_PATH = '1'
    Invoke-RestMethod 'https://astral.sh/uv/install.ps1' | Invoke-Expression
  }
}
Invoke-Native 'uv --version' { & $uv --version }

# 2. Python environment ----------------------------------------------------------------------------
Write-Step 'Python environment (.venv)'
# uv reads UV_DEFAULT_INDEX / UV_INDEX_URL itself. Otherwise reuse the index that pip is configured with
# (PIP_INDEX_URL or pip.ini), for networks that only allow an internal package feed.
if (-not $IndexUrl -and -not $env:UV_DEFAULT_INDEX -and -not $env:UV_INDEX_URL) {
  if ($env:PIP_INDEX_URL) {
    $IndexUrl = $env:PIP_INDEX_URL
  } else {
    $pipIni = @("$env:APPDATA\pip\pip.ini", "$env:USERPROFILE\pip\pip.ini", "$env:PROGRAMDATA\pip\pip.ini") |
      Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($pipIni) {
      $match = Select-String -Path $pipIni -Pattern '^\s*index-url\s*=\s*(\S+)' | Select-Object -First 1
      if ($match) { $IndexUrl = $match.Matches[0].Groups[1].Value }
    }
  }
}
$indexArgs = @()
if ($IndexUrl) {
  Write-Host "Package index: $IndexUrl"
  $indexArgs = @('--index-url', $IndexUrl)
}
$venv = Join-Path $root '.venv'
$python = Join-Path $venv 'Scripts\python.exe'
if (-not (Test-Path $python)) {
  Invoke-Native 'uv venv' { & $uv venv --python 3.13 $venv }
}
Invoke-Native 'uv pip install' {
  & $uv pip install --python $python -r (Join-Path $root 'requirements.txt') @indexArgs
}
Invoke-Native 'Python environment check' {
  & $python -c "import edge_tts, playwright; print('edge-tts and playwright are installed')"
}

# 3. ffmpeg -------------------------------------------------------------------------------------------
Write-Step 'ffmpeg'
$localFfmpeg = Join-Path $tools 'ffmpeg\bin\ffmpeg.exe'
$pathFfmpeg = Get-Command ffmpeg -ErrorAction SilentlyContinue
if ($ForceFfmpeg -or (-not $pathFfmpeg -and -not (Test-Path $localFfmpeg))) {
  $arch = if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') { 'winarm64' } else { 'win64' }
  $name = "ffmpeg-master-latest-$arch-gpl"
  $url = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/$name.zip"
  $zip = Join-Path $tools "$name.zip"
  Write-Host "Downloading $url"
  $curl = Get-Command curl.exe -ErrorAction SilentlyContinue
  if ($curl) {
    Invoke-Native "Download of $url" { & $curl.Source -fsSL -o $zip $url }
  } else {
    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $zip
  }
  $target = Join-Path $tools 'ffmpeg'
  if (Test-Path $target) { Remove-Item -Recurse -Force $target }
  Expand-Archive -Path $zip -DestinationPath $tools -Force
  Move-Item (Join-Path $tools $name) $target
  Remove-Item $zip
}
$ffmpeg = if (Test-Path $localFfmpeg) { $localFfmpeg } else { $pathFfmpeg.Source }
Invoke-Native 'ffmpeg -version' { $out = & $ffmpeg -hide_banner -version; $out[0] }

# 4. Browser ------------------------------------------------------------------------------------------
Write-Step 'Browser'
$edge = @(
  "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
  "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($edge) {
  Write-Host "Microsoft Edge: $edge"
} else {
  Write-Host 'Microsoft Edge was not found; installing Playwright Chromium (use -Channel chromium).'
  Invoke-Native 'playwright install chromium' { & $python -m playwright install chromium }
}

Write-Step 'Ready'
Write-Host 'Next: .\.github\demo-video\make-video.ps1 -Login   (one-time Microsoft Entra ID sign-in)'
Write-Host '      .\.github\demo-video\make-video.ps1           (record and render the video)'

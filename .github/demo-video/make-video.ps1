<#
.SYNOPSIS
  Records a narrated demo video with the demo-video kit (default scenario: Smart Shipyard control tower).

.DESCRIPTION
  -Login     Seeds an automation profile from an installed Microsoft Edge profile (for example FY27-Azure)
             and signs in to the app once. If Microsoft Entra ID asks for a passkey, password or MFA,
             complete it in the window that opens; later recordings reuse the session.
  (default)  Pre-flight (sign-in, warm-up, Reset demo), recording, teardown (Reset demo) and rendering:
             output\<name>.mp4 plus .srt captions, .chapters.txt, .json report, contact sheet and script.
  -Script    Prints the narration script as Markdown.

  The UI URL comes from -Url, SHIPYARD_UI_URL, UI_URL, `azd env get-value UI_URL` or the last login.
  The first run installs the toolkit (setup.ps1).

.EXAMPLE
  .\.github\demo-video\make-video.ps1 -Login -EdgeProfile FY27-Azure -Url https://ca-ui-xxxx.azurecontainerapps.io/

.EXAMPLE
  .\.github\demo-video\make-video.ps1

.EXAMPLE
  .\.github\demo-video\make-video.ps1 -Voice en-US-AvaNeural -Out .\output\shipyard-ava.mp4 -Headed
#>
[CmdletBinding()]
param(
  [switch]$Login,
  [switch]$Script,
  [string]$Url,
  [string]$EdgeProfile,
  [string]$Scenario = 'smart_shipyard',
  [string]$Voice,
  [ValidateSet('edge', 'azure', 'sapi')][string]$Tts,
  [string]$Out,
  [switch]$Headed,
  [switch]$NoCaptions,
  [switch]$KeepState,
  [switch]$KeepFrames
)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$hasFfmpeg = (Test-Path (Join-Path $root 'tools\ffmpeg\bin\ffmpeg.exe')) -or (Get-Command ffmpeg -ErrorAction SilentlyContinue)
if (-not (Test-Path $python) -or -not $hasFfmpeg) {
  & (Join-Path $root 'setup.ps1')
}

if (-not $Url -and -not $Script -and -not $env:SHIPYARD_UI_URL -and -not $env:UI_URL) {
  $azd = Get-Command azd -ErrorAction SilentlyContinue
  if ($azd) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $value = & $azd.Source env get-value UI_URL 2>$null
    $ErrorActionPreference = $previous
    if ($LASTEXITCODE -eq 0 -and $value -match '^https://') { $Url = $value.Trim() }
  }
}

$arguments = @('-m', "scenarios.$Scenario")
if ($Script) {
  $arguments += 'script'
} elseif ($Login) {
  if (-not $EdgeProfile) { throw '-Login needs -EdgeProfile (the Edge profile name, for example FY27-Azure).' }
  $arguments += @('login', '--edge-profile', $EdgeProfile)
  if ($Url) { $arguments += @('--url', $Url) }
} else {
  $arguments += 'record'
  if ($Url) { $arguments += @('--url', $Url) }
  if ($EdgeProfile) { $arguments += @('--edge-profile', $EdgeProfile) }
  if ($Voice) { $arguments += @('--voice', $Voice) }
  if ($Tts) { $arguments += @('--tts', $Tts) }
  if ($Out) { $arguments += @('--out', [IO.Path]::GetFullPath($Out)) }
  if ($Headed) { $arguments += '--headed' }
  if ($NoCaptions) { $arguments += '--no-captions' }
  if ($KeepState) { $arguments += '--keep-state' }
  if ($KeepFrames) { $arguments += '--keep-frames' }
}

$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUNBUFFERED = '1'
Push-Location $root
# Python writes warnings and tracebacks to stderr; with 'Stop', Windows PowerShell 5.1 would abort on the first
# stderr line whenever the caller redirects it, and hide the actual error. Pass every line through instead.
$previous = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
try {
  & $python @arguments 2>&1 | ForEach-Object { "$_" }
  $exitCode = $LASTEXITCODE
} finally {
  $ErrorActionPreference = $previous
  Pop-Location
}
if ($exitCode -ne 0) { throw "scenarios.$Scenario failed (exit code $exitCode)." }

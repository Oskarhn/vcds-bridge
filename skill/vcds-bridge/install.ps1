<#
  Installs vcds-bridge from the wheel next to this script (or from GitHub when there is none) and registers it with the agent app(s) on this PC.
  Asks before each change. Pass -Yes when the user has already said yes in chat (an agent's shell cannot answer prompts).
    -Agent auto|claude-code|codex|desktop|none   which apps to register with (auto: every one found)
  The settings files are edited by vcds-bridge itself (vcds-bridge setup-claude --app ...), not by this script, so
  quoting, encodings and usernames with spaces or non-ASCII letters behave the same in every PowerShell.
#>
param(
    [ValidateSet("auto", "claude-code", "codex", "desktop", "none")][string]$Agent = "auto",
    [switch]$Yes,
    [string]$Source = "https://github.com/Oskarhn/vcds-bridge/archive/refs/heads/main.zip"  # used when no wheel is next to this script
)
$ErrorActionPreference = "Stop"
$here = (Split-Path -Parent $MyInvocation.MyCommand.Path).TrimEnd("\")

$codexHome = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { "$HOME\.codex" }  # where Codex keeps its config and skills

function Ask([string]$q) {
    if ($Yes) { return $true }
    return ((Read-Host "$q [j/N]") -match "^(j|y)")
}
function Say([string]$m) { Write-Host "vcds-bridge: $m" }
function Have([string]$cmd) { return [bool](Get-Command $cmd -ErrorAction SilentlyContinue) }
function Check([string]$what) { if ($LASTEXITCODE -ne 0) { throw "$what failed (exit code $LASTEXITCODE)." } }

if ($env:OS -ne "Windows_NT") { throw "VCDS runs on Windows. Use the README for Linux (Wine)." }
$wheel = Get-ChildItem -Path $here -Filter "vcds_bridge-*.whl" |
    Sort-Object { [version](($_.Name -split "-")[1] -replace "[^0-9.].*$", "") } | Select-Object -Last 1
$package = if ($wheel) { $wheel.FullName } else { $Source }  # a zip release has the wheel; a plain GitHub copy of the skill does not
$packageName = if ($wheel) { $wheel.Name } else { $Source }

# 1. uv, the tool that installs the bridge in its own Python
if (-not (Have "uv")) {
    if (-not (Ask "uv (the Python tool installer) is missing. Install it with winget?")) { throw "uv is needed." }
    winget install --id astral-sh.uv -e --accept-package-agreements --accept-source-agreements
    Check "winget"
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
    if (-not (Have "uv")) { throw "uv was installed but this window cannot find it. Open a new PowerShell and run this script again." }
}

# 2. the bridge
if (-not (Ask "Install $packageName?")) { throw "Nothing installed." }
uv tool install --force $package
Check "uv tool install (it needs internet once, for Python and the mcp package)"
$bin = (uv tool dir --bin).Trim()
$env:Path = "$bin;$env:Path"
$bridge = Join-Path $bin "vcds-bridge.exe"
if (-not (Test-Path $bridge)) { throw "$bridge was not made." }
Say "installed: $bridge"

# 3. the agent apps
$want = @()
$desktop = @("$env:APPDATA\Claude") + @(Get-ChildItem "$env:LOCALAPPDATA\Packages" -Filter "Claude_*" -Directory -ErrorAction SilentlyContinue | ForEach-Object FullName)
if ($Agent -eq "auto") {
    if ((Have "claude") -and (Test-Path "$HOME\.claude.json")) { $want += "claude-code" }
    if ((Have "codex") -or (Test-Path $codexHome)) { $want += "codex" }
    if ($desktop | Where-Object { Test-Path $_ }) { $want += "desktop" }
    if (-not $want) { Say "no agent app found; register one later with: vcds-bridge setup-claude --app desktop|claude-code|codex" }
} elseif ($Agent -ne "none") { $want = @($Agent) }

foreach ($a in $want) {
    if ($a -eq "desktop") { Say "Close Claude Desktop completely first (also from the tray icon by the clock)." }
    if (-not (Ask "Register vcds-bridge with $a?")) { continue }
    & $bridge setup-claude --yes --app $a
    Check "registering with $a"
}

# 4. this skill, where the agent apps look for skills
foreach ($d in @("$HOME\.claude\skills", "$codexHome\skills")) {
    $dest = Join-Path $d "vcds-bridge"
    if ((Test-Path (Split-Path $d)) -and -not ($here -eq $dest.TrimEnd("\")) -and (Ask "Copy this skill to $dest?")) {
        New-Item -ItemType Directory -Force $dest | Out-Null
        Remove-Item "$dest\vcds_bridge-*.whl" -ErrorAction SilentlyContinue  # an older wheel must not win later
        if (Test-Path "$here\SKILL.md") { Copy-Item "$here\SKILL.md", "$here\install.ps1" -Destination $dest -Force }
        else { Invoke-WebRequest "https://raw.githubusercontent.com/Oskarhn/vcds-bridge/main/skill/vcds-bridge/SKILL.md" -OutFile "$dest\SKILL.md" -UseBasicParsing }  # run from a lone downloaded install.ps1
        if ($wheel) { Copy-Item $wheel.FullName -Destination $dest -Force }
    }
}

# 5. check
Say "checking:"
& $bridge doctor
Say "done. Restart the agent app so it sees the vcds_* tools (Codex lists the skill under /skills or as `$vcds-bridge). If 'vcds-bridge' is not found in a shell, use $bridge"

<#
  Installs vcds-bridge from the wheel next to this script and registers it with the agent app(s) on this PC.
  Asks before each change. Pass -Yes when the user has already said yes in chat (an agent's shell cannot answer prompts).
    -Agent auto|claude-code|codex|desktop|none   which apps to register with (auto: every one found)
#>
param(
    [ValidateSet("auto", "claude-code", "codex", "desktop", "none")][string]$Agent = "auto",
    [switch]$Yes
)
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

function Ask([string]$q) {
    if ($Yes) { return $true }
    return ((Read-Host "$q [j/N]") -match "^(j|y)")
}
function Say([string]$m) { Write-Host "vcds-bridge: $m" }
function Have([string]$cmd) { return [bool](Get-Command $cmd -ErrorAction SilentlyContinue) }

if ($env:OS -ne "Windows_NT") { throw "VCDS runs on Windows. Use the README for Linux (Wine)." }
$wheel = Get-ChildItem -Path $here -Filter "vcds_bridge-*.whl" | Sort-Object Name | Select-Object -Last 1
if (-not $wheel) { throw "No vcds_bridge-*.whl next to install.ps1." }

# 1. uv, the tool that installs the bridge in its own Python
if (-not (Have "uv")) {
    if (-not (Ask "uv (the Python tool installer) is missing. Install it with winget?")) { throw "uv is needed." }
    winget install --id astral-sh.uv -e --accept-package-agreements --accept-source-agreements
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
    if (-not (Have "uv")) { throw "uv was installed but this window cannot find it. Open a new PowerShell and run this script again." }
}

# 2. the bridge
if (-not (Ask "Install $($wheel.Name)?")) { throw "Nothing installed." }
uv tool install --force $wheel.FullName
if ($LASTEXITCODE -ne 0) { throw "uv could not install the bridge (it needs internet once, for Python and the mcp package)." }
$bin = (uv tool dir --bin).Trim()
$env:Path = "$bin;$env:Path"
$mcp = Join-Path $bin "vcds-bridge-mcp.exe"
if (-not (Test-Path $mcp)) { throw "$mcp was not made." }
Say "installed in $bin"

# 3. the agent apps
$want = @()
if ($Agent -eq "auto") {
    if (Have "claude") { $want += "claude-code" }
    if ((Have "codex") -or (Test-Path "$HOME\.codex")) { $want += "codex" }
    if (Get-ChildItem "$env:APPDATA\Claude*", "$env:LOCALAPPDATA\Packages\Claude*" -Filter "claude_desktop_config.json" -Recurse -ErrorAction SilentlyContinue) { $want += "desktop" }
} elseif ($Agent -ne "none") { $want = @($Agent) }

foreach ($a in $want) {
    if (-not (Ask "Register vcds-bridge with $a?")) { continue }
    switch ($a) {
        "claude-code" {
            try { claude mcp remove vcds-bridge --scope user 2>&1 | Out-Null } catch { }  # fine when it was not there
            $json = (@{ type = "stdio"; command = $mcp; timeout = 1200000 } | ConvertTo-Json -Compress) -replace '"', '\"'
            claude mcp add-json --scope user vcds-bridge $json
        }
        "codex" {
            $cfg = "$HOME\.codex\config.toml"
            New-Item -ItemType Directory -Force (Split-Path $cfg) | Out-Null
            if ((Test-Path $cfg) -and (Select-String -Path $cfg -SimpleMatch "[mcp_servers.vcds-bridge]" -Quiet)) { Say "codex already has it" }
            else {
                $esc = $mcp -replace '\\', '\\'
                Add-Content $cfg "`n[mcp_servers.vcds-bridge]`ncommand = `"$esc`"`nstartup_timeout_sec = 30`ntool_timeout_sec = 1200"
            }
        }
        "desktop" {
            Say "Close Claude Desktop completely first (also from the tray icon by the clock)."
            if ($Yes) { vcds-bridge setup-claude --yes } else { vcds-bridge setup-claude }
        }
    }
}

# 4. this skill, where the agent apps look for skills
foreach ($d in @("$HOME\.claude\skills", "$HOME\.codex\skills")) {
    if ((Test-Path (Split-Path $d)) -and -not ($here -like "$d*") -and (Ask "Copy this skill to $d\vcds-bridge?")) {
        New-Item -ItemType Directory -Force "$d\vcds-bridge" | Out-Null
        Copy-Item "$here\SKILL.md", "$here\install.ps1", $wheel.FullName -Destination "$d\vcds-bridge" -Force
    }
}

# 5. check
Say "checking:"
vcds-bridge doctor
Say "done. Restart the agent app so it sees the vcds_* tools."

<#
.SYNOPSIS
    Provisions WSL2 + Ubuntu + SANS SIFT (server mode via Cast) on Windows and runs
    the multi-backend protocol-sift installer inside WSL2.

.DESCRIPTION
    Windows PowerShell 5.1+ compatible wizard for DFIR workstations.
    Supports:
      - Checking host RAM, NVIDIA GPU, and WSL2 .wslconfig memory caps
      - Installing Ubuntu in WSL2 if missing
      - Optionally enabling systemd in /etc/wsl.conf
      - Deploying SANS SIFT CLI tools via ekristen/cast (mode=server)
      - Staging the installer (and optional airgap bundle) into WSL2
      - Running install.sh or launching psift-gui.py inside WSL2

.EXAMPLE
    .\Install-ProtocolSiftWSL.ps1 -Backend ollama -PermissionProfile dfir-safe -DryRun
#>
[CmdletBinding()]
param(
    [string]$Distro = "Ubuntu-24.04",

    [ValidateSet("bedrock", "ollama", "airgap", "anthropic")]
    [string]$Backend = "ollama",

    [string]$Model = "",
    [string]$Region = "us-east-1",
    [string]$AwsProfile = "",

    [ValidateSet("aws-sso", "secrets-manager", "env", "keyring", "none")]
    [string]$CredentialMode = "",

    [string]$SecretId = "",

    [ValidateSet("upstream", "dfir-safe")]
    [string]$PermissionProfile = "upstream",

    [int]$ContextWindow = 0,
    [switch]$AllowAnyProvider,
    [switch]$EnableSystemd,
    [switch]$SkipSiftInstall,
    [string]$CastVersion = "latest",
    [string]$AirgapBundleDir = "",
    [switch]$LaunchGui,
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if ($Backend -eq "anthropic") {
    throw "Backend 'anthropic' (direct public Anthropic API) is disabled by security policy. Use 'bedrock', 'ollama', or 'airgap'."
}

if (-not $CredentialMode) {
    $CredentialMode = if ($Backend -eq "bedrock") { "aws-sso" } else { "none" }
}

if ($Backend -eq "bedrock" -and $CredentialMode -eq "secrets-manager" -and -not $SecretId) {
    throw "-SecretId is required when -Backend bedrock and -CredentialMode secrets-manager."
}

if ($Backend -eq "airgap") {
    if (-not $AirgapBundleDir) {
        throw "-AirgapBundleDir is required in airgap mode."
    }
    if (-not (Test-Path -LiteralPath $AirgapBundleDir -PathType Container)) {
        throw "Airgap bundle directory not found: $AirgapBundleDir"
    }
    if (-not $Model) {
        throw "-Model is required in airgap mode."
    }
    if (-not $SkipSiftInstall) {
        throw "Airgap mode refuses downloading Cast/SIFT from GitHub. Pre-install SIFT offline and pass -SkipSiftInstall."
    }
}

function Convert-WindowsPathToWsl {
    param([Parameter(Mandatory = $true)][string]$WinPath)
    $resolved = [System.IO.Path]::GetFullPath($WinPath)
    if ($resolved -match '^([A-Za-z]):\\(.*)$') {
        $drive = $Matches[1].ToLowerInvariant()
        $rest = $Matches[2] -replace '\\', '/'
        return "/mnt/$drive/$rest"
    }
    throw "Cannot convert non-drive Windows path to WSL path: $WinPath"
}

function Convert-ToBashSingleQuoted {
    param([Parameter(Mandatory = $true)][string]$Value)
    return "'" + ($Value -replace "'", "'""'""'") + "'"
}

function Get-HostDiagnostics {
    $ramGb = 0.0
    try {
        $cs = Get-CimInstance -ClassName Win32_ComputerSystem -ErrorAction Stop
        $ramGb = [math]::Round($cs.TotalPhysicalMemory / 1GB, 2)
    } catch {
        $ramGb = 0.0
    }

    $gpus = @()
    $nvidiaSmi = Get-Command nvidia-smi.exe -ErrorAction SilentlyContinue
    if ($nvidiaSmi) {
        try {
            $out = & $nvidiaSmi.Source --query-gpu=name,memory.total --format=csv,noheader,nounits 2>$null
            foreach ($line in $out) {
                if ($line -match '^(.+),\s*(\d+)$') {
                    $gpus += [pscustomobject]@{
                        Name = $Matches[1].Trim()
                        VramGb = [math]::Round(([int]$Matches[2]) / 1024.0, 2)
                    }
                }
            }
        } catch {}
    }
    if ($gpus.Count -eq 0) {
        try {
            $vcs = Get-CimInstance -ClassName Win32_VideoController -ErrorAction Stop
            foreach ($vc in $vcs) {
                if ($vc.Name) {
                    $gpus += [pscustomobject]@{ Name = $vc.Name; VramGb = 0 }
                }
            }
        } catch {}
    }

    $wslConfigPath = Join-Path $env:USERPROFILE ".wslconfig"
    $hasWslConfig = Test-Path -LiteralPath $wslConfigPath
    return [pscustomobject]@{
        HostRamGb = $ramGb
        Gpus = $gpus
        HasWslConfig = $hasWslConfig
        WslConfigPath = $wslConfigPath
    }
}

function Invoke-WslBash {
    param(
        [Parameter(Mandatory = $true)][string]$TargetDistro,
        [Parameter(Mandatory = $true)][string]$Script,
        [switch]$DryRunMode
    )
    if ($DryRunMode) {
        Write-Host "[DRY-RUN] wsl.exe -d $TargetDistro -e bash -l <temp-script.sh>" -ForegroundColor Yellow
        Write-Host $Script -ForegroundColor DarkGray
        return 0
    }
    $lfScript = ($Script -replace "`r`n", "`n") + "`n"
    $tempWin = Join-Path ([System.IO.Path]::GetTempPath()) ("psift-wsl-" + [guid]::NewGuid().ToString("N") + ".sh")
    $utf8NoBom = New-Object System.Text.UTF8Encoding $false
    [System.IO.File]::WriteAllText($tempWin, $lfScript, $utf8NoBom)
    try {
        $wslTemp = Convert-WindowsPathToWsl -WinPath $tempWin
        & wsl.exe -d $TargetDistro -e bash -l $wslTemp | Out-Host
        return [int]$LASTEXITCODE
    } finally {
        Remove-Item -LiteralPath $tempWin -Force -ErrorAction SilentlyContinue
    }
}

$ScriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$diag = Get-HostDiagnostics

Write-Host "=== protocol-sift Windows WSL2 + SIFT Wizard ===" -ForegroundColor Cyan
Write-Host ("Host RAM: {0} GB | Distro: {1} | Backend: {2}" -f $diag.HostRamGb, $Distro, $Backend)
foreach ($g in $diag.Gpus) {
    Write-Host ("GPU: {0} ({1} GB VRAM)" -f $g.Name, $g.VramGb)
}
if (-not $diag.HasWslConfig) {
    Write-Warning ("No {0} found. WSL2 caps Linux VM RAM at ~50% of host RAM by default; create .wslconfig if needed." -f $diag.WslConfigPath)
}
Write-Host "DFIR Note: Store disk images/memory dumps inside the WSL Linux filesystem (~/cases) rather than /mnt/c for speed and reliability." -ForegroundColor DarkGray

# 1. Verify WSL availability
$wslCmd = Get-Command wsl.exe -ErrorAction SilentlyContinue
if (-not $wslCmd -and -not $DryRun) {
    throw "wsl.exe not found. Enable WSL2 on Windows 10/11 first (`wsl --install --no-distribution`)."
}

$installedDistros = @()
if ($wslCmd -and -not $DryRun) {
    $rawList = & wsl.exe -l -q 2>$null
    if ($LASTEXITCODE -eq 0 -and $rawList) {
        $installedDistros = @($rawList | ForEach-Object { ($_ -replace "`0", "").Trim() } | Where-Object { $_ })
    }
}

if ($installedDistros -notcontains $Distro) {
    if ($DryRun) {
        Write-Host "[DRY-RUN] Would install WSL distro: wsl.exe --install -d $Distro" -ForegroundColor Yellow
    } else {
        Write-Host "Installing WSL2 distro $Distro..."
        & wsl.exe --install -d $Distro
        if ($LASTEXITCODE -ne 0) {
            throw "wsl --install -d $Distro failed with code $LASTEXITCODE"
        }
        Write-Host "Complete initial UNIX username/password setup in the Ubuntu window, then press Enter to continue."
        Read-Host | Out-Null
    }
}

# 2. Optional systemd enablement inside WSL2
if ($EnableSystemd) {
    $systemdScript = @'
set -euo pipefail
sudo mkdir -p /etc
if [ -f /etc/wsl.conf ] && grep -qE '^systemd\s*=\s*true' /etc/wsl.conf; then
  echo "systemd=true already present in /etc/wsl.conf"
else
  printf '\n[boot]\nsystemd=true\n' | sudo tee -a /etc/wsl.conf >/dev/null
  echo "Added systemd=true to /etc/wsl.conf"
fi
'@
    $rc = Invoke-WslBash -TargetDistro $Distro -Script $systemdScript -DryRunMode:$DryRun
    if ($rc -ne 0) { throw "Failed configuring /etc/wsl.conf inside $Distro" }
    if (-not $DryRun) {
        Write-Host "Restarting WSL2 instance so systemd activates..."
        & wsl.exe --shutdown
    } else {
        Write-Host "[DRY-RUN] wsl.exe --shutdown" -ForegroundColor Yellow
    }
}

# 3. Install Cast + SANS SIFT (server mode) inside WSL2
if (-not $SkipSiftInstall) {
    $siftScript = @"
set -euo pipefail
export PATH="`$HOME/.local/bin:/usr/local/bin:`$PATH"
if ! command -v python3 >/dev/null 2>&1 || ! command -v git >/dev/null 2>&1 || ! command -v curl >/dev/null 2>&1; then
  sudo apt-get update
  sudo apt-get install -y python3 python3-pip git curl ca-certificates
fi

CAST_VER="$CastVersion"
NEED_CAST=0
if ! command -v cast >/dev/null 2>&1; then
  NEED_CAST=1
elif cast --version 2>/dev/null | grep -qE '0\.[0-9]+\.[0-9]+'; then
  echo "Upgrading legacy Cast (pre-1.0 uses decommissioned repo.saltproject.io)..."
  NEED_CAST=1
fi

if [ "`$NEED_CAST" -eq 1 ]; then
  if [ "`$CAST_VER" = "latest" ]; then
    CAST_URL=`$(python3 -c '
import json, urllib.request
fallback = "https://github.com/ekristen/cast/releases/download/v1.0.44/cast_linux_amd64.tar.gz"
try:
    req = urllib.request.Request("https://api.github.com/repos/ekristen/cast/releases/latest", headers={"User-Agent": "psift-installer"})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.load(r)
    assets = data.get("assets", [])
    debs = [a["browser_download_url"] for a in assets if a.get("name", "").endswith(("linux-amd64.deb", "linux_amd64.deb"))]
    tgzs = [a["browser_download_url"] for a in assets if ("linux-amd64" in a.get("name", "") or "linux_amd64" in a.get("name", "")) and a.get("name", "").endswith((".tar.gz", ".tgz"))]
    bins = [a["browser_download_url"] for a in assets if a.get("name", "") in ("cast_linux_amd64", "cast-linux-amd64")]
    print((tgzs or debs or bins or [fallback])[0])
except Exception:
    print(fallback)
')
  else
    CAST_URL="https://github.com/ekristen/cast/releases/download/`${CAST_VER}/cast_linux_amd64.tar.gz"
  fi
  if echo "`$CAST_URL" | grep -qE '\.deb$'; then
    tmpdeb="/tmp/cast-install.deb"
    curl -fsSL "`$CAST_URL" -o "`$tmpdeb"
    sudo dpkg -i "`$tmpdeb"
    rm -f "`$tmpdeb"
  elif echo "`$CAST_URL" | grep -qE '\.(tar\.gz|tgz)$'; then
    sudo dpkg -r cast >/dev/null 2>&1 || true
    tmptgz="/tmp/cast-install.tgz"
    curl -fsSL "`$CAST_URL" -o "`$tmptgz"
    sudo tar -xzf "`$tmptgz" -C /usr/local/bin cast
    sudo chmod +x /usr/local/bin/cast
    rm -f "`$tmptgz"
  else
    sudo dpkg -r cast >/dev/null 2>&1 || true
    sudo curl -fsSL "`$CAST_URL" -o /usr/local/bin/cast
    sudo chmod +x /usr/local/bin/cast
  fi
fi
sudo cast install --mode=server teamdfir/sift-saltstack
"@
    $rc = Invoke-WslBash -TargetDistro $Distro -Script $siftScript -DryRunMode:$DryRun
    if ($rc -ne 0) { throw "SIFT installation via Cast failed inside $Distro" }
}

# 4. Copy installer into WSL ~/protocol-sift-multibackend and invoke install.sh or GUI
$wslSourcePath = Convert-WindowsPathToWsl -WinPath $ScriptRoot
$installerArgs = @("--backend", $Backend, "--permission-profile", $PermissionProfile)
if ($Model) { $installerArgs += @("--model", $Model) }
if ($Backend -eq "bedrock") {
    $installerArgs += @("--region", $Region)
    if ($AwsProfile) { $installerArgs += @("--aws-profile", $AwsProfile) }
}
if ($CredentialMode) { $installerArgs += @("--credential-mode", $CredentialMode) }
if ($SecretId) { $installerArgs += @("--secret-id", $SecretId) }
if ($ContextWindow -gt 0) { $installerArgs += @("--context-window", [string]$ContextWindow) }
if ($AllowAnyProvider) { $installerArgs += "--allow-any-provider" }

if ($Backend -eq "airgap") {
    $wslBundle = Convert-WindowsPathToWsl -WinPath $AirgapBundleDir
    $installerArgs += @(
        "--repo-source", "$wslBundle/protocol-sift",
        "--airgap-claude-bin", "$wslBundle/claude",
        "--airgap-models-dir", "$wslBundle/ollama-models"
    )
    $ollamaTgz = Join-Path $AirgapBundleDir "ollama-linux-amd64.tgz"
    if (Test-Path -LiteralPath $ollamaTgz) {
        $installerArgs += @("--airgap-ollama-archive", "$wslBundle/ollama-linux-amd64.tgz")
    }
}

$quotedArgs = ($installerArgs | ForEach-Object { Convert-ToBashSingleQuoted $_ }) -join " "
$quotedSource = Convert-ToBashSingleQuoted $wslSourcePath

if ($LaunchGui) {
    $runScript = @"
set -euo pipefail
export PATH="`$HOME/.local/bin:/usr/local/bin:`$PATH"
mkdir -p ~/protocol-sift-multibackend
cp -r $quotedSource/. ~/protocol-sift-multibackend/
chmod +x ~/protocol-sift-multibackend/install.sh ~/protocol-sift-multibackend/psift-gui.py
cd ~/protocol-sift-multibackend
python3 ./psift-gui.py --port 8765 --no-browser
"@
    Write-Host "Starting GUI inside WSL2 (open http://127.0.0.1:8765/ in your Windows browser)..." -ForegroundColor Green
} else {
    $runScript = @"
set -euo pipefail
export PATH="`$HOME/.local/bin:/usr/local/bin:`$PATH"
mkdir -p ~/protocol-sift-multibackend
cp -r $quotedSource/. ~/protocol-sift-multibackend/
chmod +x ~/protocol-sift-multibackend/install.sh
cd ~/protocol-sift-multibackend
./install.sh $quotedArgs
~/.local/bin/psift --check
"@
}

$rc = Invoke-WslBash -TargetDistro $Distro -Script $runScript -DryRunMode:$DryRun
if ($rc -ne 0) {
    throw "protocol-sift setup inside $Distro exited with code $rc"
}

Write-Host "Completed successfully." -ForegroundColor Green

[CmdletBinding()]
param(
    [string]$HostAddress = "127.0.0.1",
    [string]$Port = "",
    [switch]$Reload,
    [switch]$NoBrowser,
    [switch]$AllowRemote
)

$ErrorActionPreference = "Stop"

function Test-LoopbackHost {
    param([string]$HostValue)
    if ([string]::IsNullOrWhiteSpace($HostValue)) {
        return $false
    }
    $normalized = $HostValue.Trim().ToLowerInvariant()
    return $normalized -in @("127.0.0.1", "localhost", "::1", "[::1]")
}

function Format-UrlHost {
    param([string]$HostValue)
    $trimmed = $HostValue.Trim()
    if ($trimmed -in @("0.0.0.0", "::", "[::]")) {
        return "127.0.0.1"
    }
    if ($trimmed.Contains(":") -and -not ($trimmed.StartsWith("[") -and $trimmed.EndsWith("]"))) {
        return "[${trimmed}]"
    }
    return $trimmed
}

function ConvertTo-ValidPort {
    param(
        [string]$RawValue,
        [string]$SourceLabel
    )
    $trimmed = if ($null -eq $RawValue) { "" } else { $RawValue.Trim() }
    if (-not ($trimmed -match '^[0-9]+$')) {
        throw "Invalid ${SourceLabel} port '${RawValue}' (must be a decimal integer 1..65535)."
    }
    [int64]$parsed = 0
    $ok = [int64]::TryParse(
        $trimmed,
        [System.Globalization.NumberStyles]::None,
        [System.Globalization.CultureInfo]::InvariantCulture,
        [ref]$parsed
    )
    if (-not $ok -or $parsed -lt 1 -or $parsed -gt 65535) {
        throw "Out-of-range ${SourceLabel} port '${RawValue}' (must be 1..65535)."
    }
    return [int]$parsed
}

function Resolve-DotenvPort {
    param([string]$DotenvPath)
    if (-not (Test-Path -LiteralPath $DotenvPath -PathType Leaf)) {
        return 0
    }
    $resolved = 0
    foreach ($rawLine in (Get-Content -LiteralPath $DotenvPath -Encoding UTF8)) {
        $line = $rawLine.Trim()
        if (-not $line -or $line.StartsWith("#")) {
            continue
        }
        if ($line.StartsWith("export ")) {
            $line = $line.Substring(7).Trim()
        }
        if ($line -match '^PORT\s*=\s*(.*)$') {
            $val = $Matches[1].Trim()
            if ($val -match '^"([^"]*)"(?:\s*#.*)?$') {
                $val = $Matches[1].Trim()
            } elseif ($val -match "^'([^']*)'(?:\s*#.*)?$") {
                $val = $Matches[1].Trim()
            } else {
                $val = [regex]::Replace($val, '[\t ]+#.*$', '').Trim()
            }
            if ($val -match '^[0-9]+$') {
                [int64]$parsed = 0
                $ok = [int64]::TryParse(
                    $val,
                    [System.Globalization.NumberStyles]::None,
                    [System.Globalization.CultureInfo]::InvariantCulture,
                    [ref]$parsed
                )
                if ($ok -and $parsed -ge 1 -and $parsed -le 65535) {
                    $resolved = [int]$parsed
                }
            }
        }
    }
    return $resolved
}

function Resolve-StudioPort {
    param(
        [string]$CliPort = "",
        [bool]$CliPortProvided = $false,
        [string]$EnvPort = "",
        [bool]$EnvPortProvided = $false,
        [string]$DotenvPath = ""
    )
    # Exact precedence: CLI -Port > process env PORT > .env PORT > 8765
    if ($CliPortProvided -or (-not $CliPortProvided -and -not [string]::IsNullOrEmpty($CliPort))) {
        return (ConvertTo-ValidPort -RawValue $CliPort -SourceLabel "-Port")
    }
    if ($EnvPortProvided -or (-not $EnvPortProvided -and -not [string]::IsNullOrEmpty($EnvPort))) {
        return (ConvertTo-ValidPort -RawValue $EnvPort -SourceLabel "PORT env")
    }
    $dotenvPort = Resolve-DotenvPort -DotenvPath $DotenvPath
    if ($dotenvPort -ge 1 -and $dotenvPort -le 65535) {
        return $dotenvPort
    }
    return 8765
}

$ProjectRoot = $PSScriptRoot
$HostAddress = if ([string]::IsNullOrWhiteSpace($HostAddress)) { "127.0.0.1" } else { $HostAddress.Trim() }

if ((-not (Test-LoopbackHost -HostValue $HostAddress)) -and (-not $AllowRemote)) {
    Write-Error "Refusing to bind to non-loopback host '$HostAddress' without explicit -AllowRemote flag. Only 127.0.0.1, localhost, and ::1 are allowed by default."
    exit 1
}

$cliPortBound = $PSBoundParameters.ContainsKey("Port")
$envPortBound = Test-Path Env:PORT
try {
    $ResolvedPort = Resolve-StudioPort `
        -CliPort $Port `
        -CliPortProvided $cliPortBound `
        -EnvPort $env:PORT `
        -EnvPortProvided $envPortBound `
        -DotenvPath (Join-Path $ProjectRoot ".env")
}
catch {
    Write-Error $_.Exception.Message
    exit 1
}

$BindHost = $HostAddress.TrimStart('[').TrimEnd(']')
$BrowseHost = Format-UrlHost -HostValue $HostAddress
$AppUrl = "http://${BrowseHost}:${ResolvedPort}"
$HealthUrl = "${AppUrl}/api/health"

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Error "uv is not installed or not in PATH. Install uv from https://docs.astral.sh/uv/ first."
    exit 1
}

Write-Host "==============================================================" -ForegroundColor Cyan
Write-Host " Cantonese Oral Studio -- Local Cantonese Training Workbench" -ForegroundColor Cyan
Write-Host "==============================================================" -ForegroundColor Cyan
Write-Host "Project Root : $ProjectRoot"
Write-Host "Local URL    : $AppUrl" -ForegroundColor Green
Write-Host "Health Check : $HealthUrl"
Write-Host ""

Push-Location $ProjectRoot
try {
    if (-not (Test-Path (Join-Path $ProjectRoot ".venv"))) {
        Write-Host "[1/3] Creating Python environment with uv sync..." -ForegroundColor Yellow
        & uv sync
        if ($LASTEXITCODE -ne 0) {
            exit $LASTEXITCODE
        }
    }

    $distIndex = Join-Path $ProjectRoot "frontend\dist\index.html"
    if (-not (Test-Path $distIndex)) {
        if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
            Write-Warning "frontend/dist is missing and npm was not found. API will run, but UI requires Node.js 20+/npm build."
        } else {
            Write-Host "[2/3] Building frontend bundle (frontend/dist)..." -ForegroundColor Yellow
            Push-Location (Join-Path $ProjectRoot "frontend")
            try {
                if (-not (Test-Path "node_modules")) {
                    & npm install
                    if ($LASTEXITCODE -ne 0) {
                        exit $LASTEXITCODE
                    }
                }
                & npm run build
                if ($LASTEXITCODE -ne 0) {
                    exit $LASTEXITCODE
                }
            }
            finally {
                Pop-Location
            }
        }
    }

    $browserJob = $null
    if (-not $NoBrowser) {
        $browserJob = Start-Job -ScriptBlock {
            param($healthUrl, $openUrl)
            for ($i = 0; $i -lt 40; $i++) {
                Start-Sleep -Milliseconds 250
                try {
                    $resp = Invoke-WebRequest -Uri $healthUrl -UseBasicParsing -TimeoutSec 2
                    if ($resp.StatusCode -eq 200) {
                        Start-Process $openUrl
                        break
                    }
                }
                catch {
                    # Server still starting up
                }
            }
        } -ArgumentList $HealthUrl, $AppUrl
    }

    try {
        Write-Host "[3/3] Starting server on $AppUrl ..." -ForegroundColor Green
        $uvicornArgs = @(
            "run",
            "uvicorn",
            "backend.app:app",
            "--host", $BindHost,
            "--port", "$ResolvedPort"
        )
        if ($Reload) {
            $uvicornArgs += "--reload"
        }
        & uv @uvicornArgs
        if ($LASTEXITCODE -ne 0) {
            exit $LASTEXITCODE
        }
    }
    finally {
        if ($null -ne $browserJob) {
            Stop-Job -Job $browserJob -ErrorAction SilentlyContinue | Out-Null
            Remove-Job -Job $browserJob -Force -ErrorAction SilentlyContinue | Out-Null
        }
    }
}
finally {
    Pop-Location
}

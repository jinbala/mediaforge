# Run from PowerShell 5.1 or later. Diagnose is read-only.
[CmdletBinding()]
param(
    [ValidateSet('Start', 'Diagnose')]
    [string]$Action = 'Diagnose',
    [switch]$LocalMilvus,
    [string]$ApiUrl = 'http://localhost:8100',
    [string]$WebUrl = 'http://localhost:3100'
)

$ErrorActionPreference = 'Stop'
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw 'Docker CLI is missing. Install and start Docker Desktop first.'
}

$root = Split-Path -Parent $PSScriptRoot
if (-not (Test-Path -LiteralPath (Join-Path $root '.env'))) {
    throw 'Create .env from .env.example and follow the README configuration instructions.'
}
Push-Location -LiteralPath $root
try {
    $options = @('--project-directory', $root, '-f', (Join-Path $root 'docker-compose.yml'))
    if ($LocalMilvus) { $options += @('--profile', 'local-milvus') }
    docker compose @options config --quiet
    if ($LASTEXITCODE -ne 0) { throw 'Docker Compose could not validate the local configuration.' }

    if ($Action -eq 'Start') {
        docker compose @options build
        if ($LASTEXITCODE -ne 0) { throw 'Image build failed. Review the service and build error above.' }
        docker compose @options up -d --no-build
        if ($LASTEXITCODE -ne 0) { throw 'Startup did not finish. Run this script with -Action Diagnose.' }
    }
    docker compose @options ps --all
    if ($LASTEXITCODE -ne 0) { throw 'Docker Desktop or the selected Docker context is unavailable.' }

    try {
        $ready = Invoke-RestMethod -Uri "$($ApiUrl.TrimEnd('/'))/ready" -TimeoutSec 8
        Write-Output ($ready | ConvertTo-Json -Depth 5)
    } catch {
        Write-Warning 'API readiness is unavailable or degraded. Check the API and migration services above.'
    }

    docker compose @options exec -T api python -m mediaforge.gateway.routers.operations
    if ($LASTEXITCODE -ne 0) { Write-Warning 'Detailed checks require the API container to be running.' }

    try {
        $web = Invoke-WebRequest -Uri "$($WebUrl.TrimEnd('/'))/login" -UseBasicParsing -TimeoutSec 8
        Write-Output "Login page HTTP $($web.StatusCode) at $WebUrl/login"
    } catch {
        Write-Warning 'Login page is unavailable. Check the frontend service above.'
    }
} finally {
    Pop-Location
}

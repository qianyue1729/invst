[CmdletBinding()]
param(
    [string]$Dsn = "postgresql://invst:invst-dev-only@127.0.0.1:5432/invst"
)

$ErrorActionPreference = "Stop"
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path

$listener = Get-NetTCPConnection -State Listen -LocalPort 5432 -ErrorAction SilentlyContinue
if (-not $listener) {
    $docker = Get-Command docker -ErrorAction SilentlyContinue
    if (-not $docker) {
        throw "PostgreSQL is not listening on 5432 and Docker is unavailable"
    }
    Push-Location $projectRoot
    try {
        & $docker.Source compose up -d postgres
        if ($LASTEXITCODE -ne 0) {
            throw "docker compose could not start the demo PostgreSQL service"
        }
    }
    finally {
        Pop-Location
    }
}

$ready = $false
$env:INVST_DEMO_POSTGRES_DSN = $Dsn
for ($attempt = 0; $attempt -lt 60; $attempt++) {
    try {
        Push-Location $projectRoot
        uv run python -c "import os; from invst.adapters.postgres import apply_migrations; apply_migrations(os.environ['INVST_DEMO_POSTGRES_DSN'])"
        if ($LASTEXITCODE -eq 0) {
            $ready = $true
            break
        }
    }
    catch {}
    finally {
        Pop-Location
    }
    Start-Sleep -Milliseconds 500
}
if (-not $ready) {
    throw "Demo PostgreSQL did not become ready or migrations failed"
}

Write-Host "Demo PostgreSQL ready; canonical migrations verified"

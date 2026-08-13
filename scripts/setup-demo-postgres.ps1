[CmdletBinding()]
param(
    [string]$Dsn = "postgresql://invst:invst-dev-only@127.0.0.1:5432/invst"
)

$ErrorActionPreference = "Stop"
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$databaseUri = [System.Uri]$Dsn
$postgresPort = $databaseUri.Port
if ($postgresPort -lt 1) {
    throw "PostgreSQL DSN must include a valid TCP port"
}

$listener = Get-NetTCPConnection -State Listen -LocalPort $postgresPort -ErrorAction SilentlyContinue
if (-not $listener) {
    $docker = Get-Command docker -ErrorAction SilentlyContinue
    if (-not $docker) {
        throw "PostgreSQL is not listening on $postgresPort and Docker is unavailable"
    }
    $env:INVST_POSTGRES_PORT = "$postgresPort"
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
        uv run python -c "import os; from invst.adapters.postgres import apply_migrations; apply_migrations(os.environ['INVST_DEMO_POSTGRES_DSN'])" *> $null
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
    throw "Demo PostgreSQL at $($databaseUri.Host):$postgresPort did not become ready, authenticate, or accept migrations"
}

Write-Host "Demo PostgreSQL ready; canonical migrations verified"

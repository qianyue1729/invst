[CmdletBinding()]
param(
    [ValidateSet("auto", "offline", "deepseek", "openai")]
    [string]$Mode = "auto",
    [string]$Model = "",
    [int]$Port = 2024
)

$ErrorActionPreference = "Stop"
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$env:PYTHONUTF8 = "1"
$env:INVST_DEMO_MODE = $Mode
& (Join-Path $PSScriptRoot "setup-demo-dataset.ps1")
& (Join-Path $PSScriptRoot "setup-demo-postgres.ps1")
$env:INVST_DEMO_POSTGRES_DSN = "postgresql://invst:invst-dev-only@127.0.0.1:5432/invst"

if ($Mode -eq "openai") {
    if (-not $Model) {
        $Model = $env:INVST_DEMO_MODEL
    }
    if (-not $Model) {
        throw "OpenAI mode requires -Model or INVST_DEMO_MODEL"
    }
    if (-not $env:OPENAI_API_KEY) {
        throw "OpenAI mode requires OPENAI_API_KEY"
    }
    $env:INVST_DEMO_MODEL = $Model
}

Push-Location $projectRoot
try {
    uv run langgraph dev `
        --config langgraph.json `
        --host 127.0.0.1 `
        --port $Port `
        --no-browser `
        --allow-blocking
}
finally {
    Pop-Location
}

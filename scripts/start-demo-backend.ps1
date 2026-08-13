[CmdletBinding()]
param(
    [ValidateSet("auto", "offline", "deepseek", "openai")]
    [string]$Mode = "auto",
    [string]$Model = "",
    [ValidateSet("agentcyberrange-range6", "splunk-first-time-windows-service", "dedale-apt-2.5g")]
    [string]$Scenario = "agentcyberrange-range6",
    [string]$PostgresDsn = "postgresql://invst:invst-dev-only@127.0.0.1:5432/invst",
    [int]$Port = 2024
)

$ErrorActionPreference = "Stop"
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$env:PYTHONUTF8 = "1"
$env:INVST_DEMO_MODE = $Mode
$env:INVST_DEMO_SCENARIO = $Scenario
if ($Scenario -eq "dedale-apt-2.5g") {
    $env:INVST_PROVIDER_PORT_FACTORY = "invst.providers.dedale.wiring:create_runtime_ports"
    $env:INVST_DEMO_DISABLE_TOKEN_BUDGET = "true"
}
& (Join-Path $PSScriptRoot "setup-demo-dataset.ps1") -Scenario $Scenario
& (Join-Path $PSScriptRoot "setup-demo-postgres.ps1") -Dsn $PostgresDsn
$env:INVST_DEMO_POSTGRES_DSN = $PostgresDsn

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

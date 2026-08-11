[CmdletBinding()]
param(
    [int]$Port = 3000
)

$ErrorActionPreference = "Stop"
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$uiPath = Join-Path $projectRoot ".demo\deep-agents-ui"

if (-not (Test-Path (Join-Path $uiPath "node_modules"))) {
    & (Join-Path $PSScriptRoot "setup-demo-ui.ps1")
}

Push-Location $uiPath
try {
    yarn dev --hostname 127.0.0.1 --port $Port
}
finally {
    Pop-Location
}

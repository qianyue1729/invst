[CmdletBinding()]
param(
    [ValidateSet("auto", "offline", "deepseek", "openai")]
    [string]$Mode = "auto",
    [string]$Model = "",
    [ValidateSet("agentcyberrange-range6", "splunk-first-time-windows-service", "dedale-apt-2.5g")]
    [string]$Scenario = "agentcyberrange-range6",
    [int]$BackendPort = 2024,
    [int]$UiPort = 3000,
    [string]$PostgresDsn = "postgresql://invst:invst-dev-only@127.0.0.1:5432/invst",
    [string]$ListenAddress = "127.0.0.1",
    [string]$BackendListenAddress = "127.0.0.1",
    [switch]$SkipDatasetSetup,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$uiPath = Join-Path $projectRoot ".demo\deep-agents-ui"
$runPath = Join-Path $projectRoot ".demo\run"

foreach ($port in @($BackendPort, $UiPort)) {
    $listener = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue
    if ($listener) {
        throw "Port $port is already in use"
    }
}

if (Test-Path (Join-Path $uiPath "node_modules")) {
    & (Join-Path $PSScriptRoot "setup-demo-ui.ps1") -SkipInstall
}
else {
    & (Join-Path $PSScriptRoot "setup-demo-ui.ps1")
}
if (-not $SkipDatasetSetup) {
    & (Join-Path $PSScriptRoot "setup-demo-dataset.ps1") -Scenario $Scenario
}
& (Join-Path $PSScriptRoot "setup-demo-postgres.ps1") -Dsn $PostgresDsn

if (-not (Test-Path $runPath)) {
    New-Item -ItemType Directory -Path $runPath | Out-Null
}
$backendOut = Join-Path $runPath "backend.stdout.log"
$backendErr = Join-Path $runPath "backend.stderr.log"
$uiOut = Join-Path $runPath "ui.stdout.log"
$uiErr = Join-Path $runPath "ui.stderr.log"

$env:PYTHONUTF8 = "1"
$env:INVST_DEMO_MODE = $Mode
$env:INVST_DEMO_SCENARIO = $Scenario
$env:INVST_DEMO_POSTGRES_DSN = $PostgresDsn
if ($Scenario -eq "dedale-apt-2.5g") {
    $env:INVST_PROVIDER_PORT_FACTORY = "invst.providers.dedale.wiring:create_runtime_ports"
    $env:INVST_DEMO_DISABLE_TOKEN_BUDGET = "true"
}
if ($Mode -eq "openai") {
    if (-not $Model) {
        $Model = $env:INVST_DEMO_MODEL
    }
    if (-not $Model -or -not $env:OPENAI_API_KEY) {
        throw "OpenAI mode requires -Model (or INVST_DEMO_MODEL) and OPENAI_API_KEY"
    }
    $env:INVST_DEMO_MODEL = $Model
}

$uv = (Get-Command uv -ErrorAction Stop).Source
$yarn = (Get-Command yarn.cmd -ErrorAction Stop).Source
$env:INVST_DEMO_BACKEND_URL = "http://127.0.0.1:$BackendPort"
if ($ListenAddress -eq "0.0.0.0") {
    $env:INVST_DEMO_ALLOWED_DEV_ORIGINS = ((Get-NetIPAddress -AddressFamily IPv4 `
        -ErrorAction SilentlyContinue | Where-Object {
            $_.IPAddress -ne "127.0.0.1" -and $_.IPAddress -notlike "169.254.*"
        } | Select-Object -ExpandProperty IPAddress -Unique) -join ",")
}
$backendArgs = @(
    "run", "langgraph", "dev", "--config", "langgraph.json",
    "--host", $BackendListenAddress, "--port", "$BackendPort", "--no-browser", "--allow-blocking"
)
$uiArgs = @("dev", "--hostname", $ListenAddress, "--port", "$UiPort")

$backend = Start-Process -FilePath $uv -ArgumentList $backendArgs `
    -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput $backendOut -RedirectStandardError $backendErr
$ui = Start-Process -FilePath $yarn -ArgumentList $uiArgs `
    -WorkingDirectory $uiPath -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput $uiOut -RedirectStandardError $uiErr

@{
    backend_pid = $backend.Id
    ui_pid = $ui.Id
    backend_port = $BackendPort
    ui_port = $UiPort
    scenario = $Scenario
    listen_address = $ListenAddress
    backend_listen_address = $BackendListenAddress
    started_at = (Get-Date).ToString("o")
} | ConvertTo-Json | Set-Content -Encoding UTF8 (Join-Path $runPath "demo-processes.json")

try {
    $backendHealthAddress = if ($BackendListenAddress -eq "0.0.0.0") {
        "127.0.0.1"
    }
    else {
        $BackendListenAddress
    }
    $uiHealthAddress = if ($ListenAddress -eq "0.0.0.0") { "127.0.0.1" } else { $ListenAddress }
    $backendReady = $false
    $uiReady = $false
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        if (-not $backendReady) {
            try {
                Invoke-WebRequest "http://$backendHealthAddress`:$BackendPort/ok" -UseBasicParsing | Out-Null
                $backendReady = $true
            }
            catch {}
        }
        if (-not $uiReady) {
            try {
                Invoke-WebRequest "http://$uiHealthAddress`:$UiPort" -UseBasicParsing | Out-Null
                $uiReady = $true
            }
            catch {}
        }
        if ($backendReady -and $uiReady) {
            break
        }
        Start-Sleep -Milliseconds 500
    }
    if (-not $backendReady -or -not $uiReady) {
        throw "Demo startup timed out. Inspect logs in $runPath"
    }
}
catch {
    Stop-Process -Id $backend.Id, $ui.Id -Force -ErrorAction SilentlyContinue
    throw
}

Write-Host "Deep Agent backend: http://$BackendListenAddress`:$BackendPort"
Write-Host "Deep Agents UI:     http://$ListenAddress`:$UiPort"
Write-Host "Assistant ID:       alert_tracing"
Write-Host "Scenario:           $Scenario"
Write-Host "Logs:               $runPath"

if (-not $NoBrowser) {
    Start-Process "http://$ListenAddress`:$UiPort"
}

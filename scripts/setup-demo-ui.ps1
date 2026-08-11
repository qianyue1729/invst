[CmdletBinding()]
param(
    [switch]$SkipInstall
)

$ErrorActionPreference = "Stop"
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$demoRoot = Join-Path $projectRoot ".demo"
$uiPath = Join-Path $demoRoot "deep-agents-ui"
$repository = "https://github.com/langchain-ai/deep-agents-ui.git"
$pinnedCommit = "f6a4f34565b42688be06498031fc9351c152614e"

if (-not (Test-Path $demoRoot)) {
    New-Item -ItemType Directory -Path $demoRoot | Out-Null
}

if (-not (Test-Path $uiPath)) {
    git clone $repository $uiPath
}

if (-not (Test-Path (Join-Path $uiPath ".git"))) {
    throw "$uiPath exists but is not a Git checkout"
}

$currentCommit = (git -C $uiPath rev-parse HEAD).Trim()
if ($LASTEXITCODE -ne 0) {
    throw "Unable to inspect the Deep Agents UI checkout"
}
if ($currentCommit -ne $pinnedCommit) {
    git -C $uiPath fetch --depth 1 origin $pinnedCommit
    if ($LASTEXITCODE -ne 0) {
        throw "Unable to fetch pinned Deep Agents UI commit $pinnedCommit"
    }
    git -C $uiPath checkout --detach $pinnedCommit
    if ($LASTEXITCODE -ne 0) {
        throw "Unable to check out pinned Deep Agents UI commit $pinnedCommit"
    }
}

$verifiedCommit = (git -C $uiPath rev-parse HEAD).Trim()
if ($verifiedCommit -ne $pinnedCommit) {
    throw "Deep Agents UI pin verification failed: $verifiedCommit"
}

if (-not $SkipInstall) {
    Push-Location $uiPath
    try {
        yarn install --frozen-lockfile
        if ($LASTEXITCODE -ne 0) {
            throw "yarn install failed"
        }
    }
    finally {
        Pop-Location
    }
}

Write-Host "Deep Agents UI ready at $uiPath"
Write-Host "Pinned commit: $pinnedCommit"

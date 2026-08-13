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

$overlayRoot = Join-Path $projectRoot "demo-ui-overrides"
$overlayManifestPath = Join-Path $overlayRoot "overlay-manifest.json"
if (-not (Test-Path -LiteralPath $overlayManifestPath -PathType Leaf)) {
    throw "Deep Agents UI overlay manifest is missing: $overlayManifestPath"
}

$overlayManifest = Get-Content -LiteralPath $overlayManifestPath -Raw | ConvertFrom-Json
if ($overlayManifest.upstream_commit -ne $pinnedCommit) {
    throw "Deep Agents UI overlay targets $($overlayManifest.upstream_commit), expected $pinnedCommit"
}

$overlayRootFull = [System.IO.Path]::GetFullPath($overlayRoot).TrimEnd('\') + '\'
$uiPathFull = [System.IO.Path]::GetFullPath($uiPath).TrimEnd('\') + '\'
foreach ($relativePath in $overlayManifest.files) {
    if ([string]::IsNullOrWhiteSpace($relativePath) -or [System.IO.Path]::IsPathRooted($relativePath)) {
        throw "Invalid Deep Agents UI overlay path: $relativePath"
    }

    $sourcePath = [System.IO.Path]::GetFullPath((Join-Path $overlayRoot $relativePath))
    $targetPath = [System.IO.Path]::GetFullPath((Join-Path $uiPath $relativePath))
    if (-not $sourcePath.StartsWith($overlayRootFull, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Overlay source escapes the tracked overlay root: $relativePath"
    }
    if (-not $targetPath.StartsWith($uiPathFull, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Overlay target escapes the Deep Agents UI checkout: $relativePath"
    }
    if (-not (Test-Path -LiteralPath $sourcePath -PathType Leaf)) {
        throw "Tracked Deep Agents UI overlay file is missing: $sourcePath"
    }

    $targetDirectory = Split-Path -Parent $targetPath
    if (-not (Test-Path -LiteralPath $targetDirectory)) {
        New-Item -ItemType Directory -Path $targetDirectory -Force | Out-Null
    }
    Copy-Item -LiteralPath $sourcePath -Destination $targetPath -Force

    $sourceHash = (Get-FileHash -LiteralPath $sourcePath -Algorithm SHA256).Hash
    $targetHash = (Get-FileHash -LiteralPath $targetPath -Algorithm SHA256).Hash
    if ($sourceHash -ne $targetHash) {
        throw "Deep Agents UI overlay verification failed: $relativePath"
    }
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
Write-Host "Applied tracked Workbench overlay: $($overlayManifest.contract_version)"

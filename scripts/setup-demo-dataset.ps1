[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$demoRoot = Join-Path $projectRoot ".demo"
$datasetRoot = Join-Path $demoRoot "datasets\splunk-first-time-windows-service"
$commit = "4145e8b60fd8a3d44bc2170d1eb343fe7247387b"
$repository = "https://github.com/splunk/attack_data"
$basePath = "datasets/suspicious_behaviour/first_time_windows_service"

$resolvedDemoRoot = [System.IO.Path]::GetFullPath($demoRoot)
$resolvedDatasetRoot = [System.IO.Path]::GetFullPath($datasetRoot)
if (-not $resolvedDatasetRoot.StartsWith($resolvedDemoRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Dataset path escaped the project .demo directory"
}
if (-not (Test-Path $resolvedDatasetRoot)) {
    New-Item -ItemType Directory -Path $resolvedDatasetRoot -Force | Out-Null
}

$files = @(
    @{
        Name = "windows-powershell.log"
        Size = 23169613
        Sha256 = "c5ae1eceeab52982cce614fadaed33fae80ad18c9042985cc844b229734e6f92"
        Url = "https://media.githubusercontent.com/media/splunk/attack_data/$commit/$basePath/windows-powershell.log"
    },
    @{
        Name = "windows-security.log"
        Size = 6110765
        Sha256 = "f3d433e62217d332d5b640cc8c11bf5ae6cb39d6ac97207e129464bca0db5a8e"
        Url = "https://media.githubusercontent.com/media/splunk/attack_data/$commit/$basePath/windows-security.log"
    },
    @{
        Name = "windows-sysmon.log"
        Size = 18754333
        Sha256 = "169810177257faf0dad0c5ff3a11bd439d412fc8026956588f25f9baddd1d306"
        Url = "https://media.githubusercontent.com/media/splunk/attack_data/$commit/$basePath/windows-sysmon.log"
    },
    @{
        Name = "windows-system.log"
        Size = 391936
        Sha256 = "56133cf80e8f10379fb401599752699aee138ccf56716ee178d96918e6e05210"
        Url = "https://media.githubusercontent.com/media/splunk/attack_data/$commit/$basePath/windows-system.log"
    },
    @{
        Name = "dataset.yml"
        Size = 1060
        Sha256 = "aac38499a61952caa9dc16f06ed779874cf1937b950f45928ec1ae9819f1f14b"
        Url = "https://raw.githubusercontent.com/splunk/attack_data/$commit/$basePath/first_time_windows_service_old.yml"
    },
    @{
        Name = "LICENSE"
        Size = 11344
        Sha256 = "8505946b2464fa90223996d99eecbc7639a86648ca071f0cac21695be2623a0a"
        Url = "https://raw.githubusercontent.com/splunk/attack_data/$commit/LICENSE"
    }
)

$verified = foreach ($item in $files) {
    $target = Join-Path $resolvedDatasetRoot $item.Name
    $targetFull = [System.IO.Path]::GetFullPath($target)
    if (-not $targetFull.StartsWith($resolvedDatasetRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Dataset file path escaped the dataset directory: $($item.Name)"
    }

    $isValid = $false
    if (Test-Path $targetFull) {
        $existingHash = (Get-FileHash -LiteralPath $targetFull -Algorithm SHA256).Hash.ToLowerInvariant()
        $isValid = ((Get-Item -LiteralPath $targetFull).Length -eq $item.Size) -and `
            ($existingHash -eq $item.Sha256)
    }
    if (-not $isValid) {
        $download = "$targetFull.download"
        if (Test-Path $download) {
            Remove-Item -LiteralPath $download -Force
        }
        Write-Host "Downloading $($item.Name)..."
        Invoke-WebRequest -Uri $item.Url -OutFile $download -UseBasicParsing
        $downloadHash = (Get-FileHash -LiteralPath $download -Algorithm SHA256).Hash.ToLowerInvariant()
        if ((Get-Item -LiteralPath $download).Length -ne $item.Size -or `
            $downloadHash -ne $item.Sha256) {
            Remove-Item -LiteralPath $download -Force
            throw "Downloaded dataset file failed verification: $($item.Name)"
        }
        Move-Item -LiteralPath $download -Destination $targetFull -Force
    }
    [pscustomobject]@{
        name = $item.Name
        bytes = $item.Size
        sha256 = $item.Sha256
        verified = $true
    }
}

$provenance = @{
    contract_version = "public-demo-dataset-provenance.v1"
    dataset_id = "splunk-first-time-windows-service"
    repository = $repository
    commit = $commit
    license = "Apache-2.0"
    dataset_page = "https://research.splunk.com/attack_data/cc9b2672-efc9-11eb-926b-550bf0943fbb/"
    verified_at = (Get-Date).ToString("o")
    files = @($verified)
}
$provenance | ConvertTo-Json -Depth 6 | Set-Content -Encoding UTF8 `
    (Join-Path $resolvedDatasetRoot "provenance.json")

Write-Host "Open-source demo dataset ready at $resolvedDatasetRoot"
Write-Host "Pinned commit: $commit"
Write-Host "License: Apache-2.0"

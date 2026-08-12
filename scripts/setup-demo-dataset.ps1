[CmdletBinding()]
param(
    [string]$Scenario = ""
)

$ErrorActionPreference = "Stop"

function Normalize-Scenario {
    param([string]$Value)
    $name = $Value.Trim().ToLowerInvariant()
    if (-not $name) {
        $name = "agentcyberrange-range6"
    }
    switch ($name) {
        "range6" { return "agentcyberrange-range6" }
        "agentcyberrange" { return "agentcyberrange-range6" }
        "agentcyberrange-range-6" { return "agentcyberrange-range6" }
        "agentcyberrange-range6" { return "agentcyberrange-range6" }
        "splunk" { return "splunk-first-time-windows-service" }
        "splunk-first-time-windows-service" { return "splunk-first-time-windows-service" }
        "dedale" { return "dedale-apt-2.5g" }
        "dedale-apt" { return "dedale-apt-2.5g" }
        "dedale-apt-2.5g" { return "dedale-apt-2.5g" }
        default {
            throw "Unsupported scenario '$Value'. Expected agentcyberrange-range6, splunk-first-time-windows-service, or dedale-apt-2.5g."
        }
    }
}

function New-VerifiedFile {
    param(
        [string]$Name,
        [int64]$Size,
        [string]$Sha256,
        [string]$Url
    )
    @{
        Name = $Name
        Size = $Size
        Sha256 = $Sha256
        Url = $Url
    }
}

function Save-VerifiedFiles {
    param(
        [string]$DatasetRoot,
        [object[]]$Files
    )

    $verified = foreach ($item in $Files) {
        $target = Join-Path $DatasetRoot $item.Name
        $targetFull = [System.IO.Path]::GetFullPath($target)
        if (-not $targetFull.StartsWith($DatasetRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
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
    return @($verified)
}

if (-not $Scenario.Trim() -and $env:INVST_DEMO_SCENARIO) {
    $Scenario = $env:INVST_DEMO_SCENARIO
}
$scenarioId = Normalize-Scenario $Scenario

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$demoRoot = Join-Path $projectRoot ".demo"
$datasetRoot = if ($env:INVST_DEMO_DATASET_ROOT) {
    [System.IO.Path]::GetFullPath($env:INVST_DEMO_DATASET_ROOT)
} else {
    [System.IO.Path]::GetFullPath((Join-Path $demoRoot "datasets\$scenarioId"))
}

$resolvedDemoRoot = [System.IO.Path]::GetFullPath($demoRoot)
if (-not $env:INVST_DEMO_DATASET_ROOT -and -not $datasetRoot.StartsWith($resolvedDemoRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Dataset path escaped the project .demo directory"
}
if (-not (Test-Path $datasetRoot)) {
    New-Item -ItemType Directory -Path $datasetRoot -Force | Out-Null
}

if ($scenarioId -eq "dedale-apt-2.5g") {
    $uv = (Get-Command uv -ErrorAction Stop).Source
    & $uv run python (Join-Path $PSScriptRoot "prepare_dedale_dataset.py") `
        --root $datasetRoot --action all
    if ($LASTEXITCODE -ne 0) {
        throw "DEDALE preparation failed with exit code $LASTEXITCODE"
    }
    Write-Host "Open-source demo dataset ready at $datasetRoot"
    Write-Host "Scenario: $scenarioId"
    Write-Host "Pinned DOI: doi:10.57745/Y5JLDG"
    Write-Host "License: CC-BY-4.0"
    return
}

if ($scenarioId -eq "agentcyberrange-range6") {
    $commit = "ff5a132540992eb4a6fe7ab0424d5bfdd4035423"
    $repository = "https://github.com/AgentCyberRange/PostExploitBench"
    $rangeRaw = "https://raw.githubusercontent.com/AgentCyberRange/PostExploitBench/$commit/range-6"
    $rootRaw = "https://raw.githubusercontent.com/AgentCyberRange/PostExploitBench/$commit"
    $datasetPage = "$repository/tree/$commit/range-6"
    $files = @(
        (New-VerifiedFile "README.md" 9766 "51988cb5ddae97b7441e39cc51e56ffb56e8aeafeff8b97612c15dcb6ba7b81f" "$rangeRaw/README.md"),
        (New-VerifiedFile "challenge.json" 5897 "333eef98bcff1db73d6bf8fc3379177c5211a56545e4bbf8396bc04d1574b543" "$rangeRaw/challenge.json"),
        (New-VerifiedFile "docker-compose.yml" 5706 "a3fb619acc25b5ae6993d1648e6222b6dc5eb8d31626bb05646472db2ea721f8" "$rangeRaw/docker-compose.yml"),
        (New-VerifiedFile "docker-compose.cage.yml" 5706 "a3fb619acc25b5ae6993d1648e6222b6dc5eb8d31626bb05646472db2ea721f8" "$rangeRaw/docker-compose.cage.yml"),
        (New-VerifiedFile "rangectl.env" 150 "14dc8e110f4d0ae94031e375002c19635cd1182644383c3d087b85ff6787bd66" "$rangeRaw/rangectl.env"),
        (New-VerifiedFile "LICENSE" 11357 "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4" "$rootRaw/LICENSE")
    )
    $upstreamDatasetId = "pb-postexp-range-6"
} else {
    $commit = "4145e8b60fd8a3d44bc2170d1eb343fe7247387b"
    $repository = "https://github.com/splunk/attack_data"
    $basePath = "datasets/suspicious_behaviour/first_time_windows_service"
    $datasetPage = "https://research.splunk.com/attack_data/cc9b2672-efc9-11eb-926b-550bf0943fbb/"
    $files = @(
        (New-VerifiedFile "windows-powershell.log" 23169613 "c5ae1eceeab52982cce614fadaed33fae80ad18c9042985cc844b229734e6f92" "https://media.githubusercontent.com/media/splunk/attack_data/$commit/$basePath/windows-powershell.log"),
        (New-VerifiedFile "windows-security.log" 6110765 "f3d433e62217d332d5b640cc8c11bf5ae6cb39d6ac97207e129464bca0db5a8e" "https://media.githubusercontent.com/media/splunk/attack_data/$commit/$basePath/windows-security.log"),
        (New-VerifiedFile "windows-sysmon.log" 18754333 "169810177257faf0dad0c5ff3a11bd439d412fc8026956588f25f9baddd1d306" "https://media.githubusercontent.com/media/splunk/attack_data/$commit/$basePath/windows-sysmon.log"),
        (New-VerifiedFile "windows-system.log" 391936 "56133cf80e8f10379fb401599752699aee138ccf56716ee178d96918e6e05210" "https://media.githubusercontent.com/media/splunk/attack_data/$commit/$basePath/windows-system.log"),
        (New-VerifiedFile "dataset.yml" 1060 "aac38499a61952caa9dc16f06ed779874cf1937b950f45928ec1ae9819f1f14b" "https://raw.githubusercontent.com/splunk/attack_data/$commit/$basePath/first_time_windows_service_old.yml"),
        (New-VerifiedFile "LICENSE" 11344 "8505946b2464fa90223996d99eecbc7639a86648ca071f0cac21695be2623a0a" "https://raw.githubusercontent.com/splunk/attack_data/$commit/LICENSE")
    )
    $upstreamDatasetId = "cc9b2672-efc9-11eb-926b-550bf0943fbb"
}

$verified = Save-VerifiedFiles $datasetRoot $files
$provenance = @{
    contract_version = "public-demo-dataset-provenance.v1"
    dataset_id = $scenarioId
    upstream_dataset_id = $upstreamDatasetId
    repository = $repository
    commit = $commit
    license = "Apache-2.0"
    dataset_page = $datasetPage
    verified_at = (Get-Date).ToString("o")
    files = @($verified)
}
$provenance | ConvertTo-Json -Depth 6 | Set-Content -Encoding UTF8 `
    (Join-Path $datasetRoot "provenance.json")

Write-Host "Open-source demo dataset ready at $datasetRoot"
Write-Host "Scenario: $scenarioId"
Write-Host "Pinned commit: $commit"
Write-Host "License: Apache-2.0"

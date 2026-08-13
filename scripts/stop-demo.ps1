[CmdletBinding()]
param(
    [int]$BackendPort = 2024,
    [int]$UiPort = 3000
)

$ErrorActionPreference = "Stop"
$ports = @($BackendPort, $UiPort)
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$descriptorPath = Join-Path $projectRoot ".demo\run\demo-processes.json"
if (-not (Test-Path -LiteralPath $descriptorPath -PathType Leaf)) {
    throw "No tracked demo process descriptor exists at $descriptorPath; refusing to stop unowned listeners"
}

$descriptor = Get-Content -LiteralPath $descriptorPath -Raw | ConvertFrom-Json
if ($descriptor.backend_port -ne $BackendPort -or $descriptor.ui_port -ne $UiPort) {
    throw "Tracked demo uses ports $($descriptor.backend_port), $($descriptor.ui_port); pass those exact ports"
}

$processRows = @(Get-CimInstance Win32_Process)
$rootIds = @([int]$descriptor.backend_pid, [int]$descriptor.ui_pid)
$ownedIds = [System.Collections.Generic.HashSet[int]]::new()
$frontier = [System.Collections.Generic.Queue[int]]::new()
foreach ($rootId in $rootIds) {
    [void]$ownedIds.Add($rootId)
    $frontier.Enqueue($rootId)
}
while ($frontier.Count -gt 0) {
    $parentId = $frontier.Dequeue()
    foreach ($child in $processRows | Where-Object { $_.ParentProcessId -eq $parentId }) {
        $childId = [int]$child.ProcessId
        if ($ownedIds.Add($childId)) {
            $frontier.Enqueue($childId)
        }
    }
}

# Stop launchers first so they cannot respawn workers, then close every captured child.
foreach ($processId in @($rootIds + @($ownedIds | Where-Object { $_ -notin $rootIds }))) {
    Stop-Process -Id $processId -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Milliseconds 750

$remaining = Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
    Where-Object { $_.LocalPort -in $ports }
if ($remaining) {
    $owners = ($remaining | Select-Object -ExpandProperty OwningProcess -Unique) -join ", "
    throw "Demo process tree stopped, but untracked listeners remain on $($ports -join ', ') (owners: $owners)"
}

Write-Host "Stopped tracked demo process tree on ports $($ports -join ', ')"

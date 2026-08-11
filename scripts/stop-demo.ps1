[CmdletBinding()]
param(
    [int]$BackendPort = 2024,
    [int]$UiPort = 3000
)

$ErrorActionPreference = "Stop"
$ports = @($BackendPort, $UiPort)
$processIds = Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
    Where-Object { $_.LocalPort -in $ports } |
    Select-Object -ExpandProperty OwningProcess -Unique

if ($processIds) {
    Stop-Process -Id $processIds -Force -ErrorAction Stop
    Write-Host "Stopped demo listeners on ports $($ports -join ', ')"
}
else {
    Write-Host "No demo listeners found on ports $($ports -join ', ')"
}

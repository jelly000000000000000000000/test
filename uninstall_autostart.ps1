$ErrorActionPreference = "Stop"

$startupDir = [Environment]::GetFolderPath("Startup")
$targetVbs = Join-Path $startupDir "GitHubRepoWatcher_TEESimulatorRS.vbs"

if (Test-Path $targetVbs) {
    Remove-Item $targetVbs -Force
    Write-Output "Autostart removed: $targetVbs"
} else {
    Write-Output "Autostart script was not found."
}

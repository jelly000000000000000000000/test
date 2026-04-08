$ErrorActionPreference = "Stop"

$projectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$startupDir = [Environment]::GetFolderPath("Startup")
$targetVbs = Join-Path $startupDir "GitHubRepoWatcher_TEESimulatorRS.vbs"
$runBat = Join-Path $projectDir "run_watcher.bat"
$runBatEscaped = $runBat.Replace("""", """""")

if (-not (Test-Path $runBat)) {
    throw "Missing runner script: $runBat"
}

$vbsContent = @"
Set shell = CreateObject("WScript.Shell")
shell.Run Chr(34) & "$runBatEscaped" & Chr(34), 0, False
"@

Set-Content -Path $targetVbs -Value $vbsContent -Encoding ASCII

Write-Output "Autostart installed."
Write-Output "Startup folder: $startupDir"
Write-Output "Startup script: $targetVbs"

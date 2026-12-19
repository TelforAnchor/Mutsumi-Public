param([Parameter(Mandatory = $true)][string]$LogPath, [string]$PythonExe = "python")
$Host.UI.RawUI.WindowTitle = "Mutsumi - live logs"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Write-Host "Live log viewer. Closing this window does not stop the bot."
& $PythonExe -u -X utf8 (Join-Path $PSScriptRoot "follow_log.py") $LogPath

# Starts Discord Deck automatically at Windows login (minimized, no console window).
# Run again any time to repair it; run "Remove Autostart.ps1" to undo.
$here     = Split-Path -Parent $MyInvocation.MyCommand.Path
$script   = Join-Path $here 'companion\virtual_screen.py'
$startup  = [Environment]::GetFolderPath('Startup')
$link     = Join-Path $startup 'Discord Deck.lnk'

$shell = New-Object -ComObject WScript.Shell
$s = $shell.CreateShortcut($link)
$s.TargetPath       = 'C:\Windows\pyw.exe'
$s.Arguments        = "`"$script`" --minimized"
$s.WorkingDirectory = Join-Path $here 'companion'
$s.Description      = 'Discord Deck companion (drives the ESP32 screen)'
$s.Save()

Write-Host "Autostart installed: $link"
Write-Host "Target: $($s.TargetPath) $($s.Arguments)"

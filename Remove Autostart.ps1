# Stops Discord Deck starting at Windows login.
$link = Join-Path ([Environment]::GetFolderPath('Startup')) 'Discord Deck.lnk'
if (Test-Path $link) { Remove-Item $link; Write-Host "Autostart removed." } else { Write-Host "Autostart was not installed." }

# Start een lokale webserver en opent de Uitzichtkaart in je browser.
# Gebruik: rechtsklik > Uitvoeren met PowerShell, of in een terminal: .\start.ps1
$poort = 8765
Set-Location $PSScriptRoot
Start-Process "http://localhost:$poort/"
python -m http.server $poort --bind 127.0.0.1

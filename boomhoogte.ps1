# Haalt gemeten boomhoogtes (Meta & WRI, ~1 m) op voor een gebied en zet ze in de app (map boom\).
# Voorbeeld:  .\boomhoogte.ps1 lauterbrunnen "46.58,7.92" 10
# De eerste keer maakt dit script een eigen Python-omgeving (.venv) met numpy aan.
param(
  [Parameter(Mandatory = $true)][string]$Naam,
  [Parameter(Mandatory = $true)][string]$Punt,
  [double]$Straal = 10
)
Set-Location $PSScriptRoot
if (-not (Test-Path .venv\Scripts\python.exe)) {
  python -m venv .venv
  .venv\Scripts\python -m pip install --quiet numpy
}
.venv\Scripts\python tools\boomhoogte.py $Naam $Punt $Straal.ToString([cultureinfo]::InvariantCulture)

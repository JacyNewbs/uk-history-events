# Copies Jacob's live sources list into this repository, so the next run uses it.
# Run from the repository folder:   powershell -ExecutionPolicy Bypass -File scripts\sync-sources.ps1
# Then commit and push the change (GitHub Desktop, or: git add sources; git commit -m "Update sources"; git push)
param(
    [string]$From = "G:\SiteScraper\sources.csv",
    [string]$To = (Join-Path $PSScriptRoot "..\sources\south.csv")
)
if (-not (Test-Path $From)) { Write-Error "Can't find $From"; exit 1 }
Copy-Item -LiteralPath $From -Destination $To -Force
Write-Host "Copied $From to $To"
python -m ukhe check

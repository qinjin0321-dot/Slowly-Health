param(
    [string]$Python = 'python',
    [string]$DistPath = 'dist\P01',
    [string]$WorkPath = 'build\P01'
)

$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    & $Python -m PyInstaller --noconfirm --onefile --windowed `
        --distpath $DistPath --workpath $WorkPath `
        --name SlowlyHealth --add-data 'app/index.html:app' --add-data 'app/timer-float.html:app' desktop.py
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    Write-Output (Get-Item -LiteralPath (Join-Path $DistPath 'SlowlyHealth.exe')).FullName
} finally {
    Pop-Location
}

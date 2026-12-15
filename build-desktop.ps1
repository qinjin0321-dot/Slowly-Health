param([string]$Python = 'python')

$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    & $Python -m PyInstaller --noconfirm --onefile --windowed `
        --name SlowlyHealth --add-data 'app/index.html:app' --add-data 'app/timer-float.html:app' desktop.py
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    Write-Output (Join-Path $PSScriptRoot 'dist\SlowlyHealth.exe')
} finally {
    Pop-Location
}

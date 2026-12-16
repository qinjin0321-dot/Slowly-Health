param([string]$Python)

$ErrorActionPreference = 'Stop'

if ([string]::IsNullOrWhiteSpace($Python)) {
    $Python = Join-Path $env:LOCALAPPDATA 'SlowlyHealthDesktopDev\venv\Scripts\python.exe'
}

if (Test-Path -LiteralPath $Python -PathType Leaf) {
    $Python = (Resolve-Path -LiteralPath $Python).ProviderPath
} else {
    $interpreter = Get-Command -Name $Python -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($null -eq $interpreter) {
        throw 'Python was not found. Use -Python to select an interpreter with desktop-requirements.txt installed.'
    }
    $Python = $interpreter.Source
}

$profileDir = Join-Path $env:TEMP 'SlowlyHealth-P01\preview'
Write-Output "P01 preview profile: $profileDir"
Push-Location -LiteralPath $PSScriptRoot
try {
    & $Python '.\desktop.py' '--data-dir' $profileDir '--no-update-check'
    $result = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $result

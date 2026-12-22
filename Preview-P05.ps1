param([string]$Python)

$ErrorActionPreference = 'Stop'
if ([string]::IsNullOrWhiteSpace($Python)) {
    $Python = Join-Path $env:LOCALAPPDATA 'SlowlyHealthDesktopDev\venv\Scripts\python.exe'
}
if (Test-Path -LiteralPath $Python -PathType Leaf) {
    $Python = (Resolve-Path -LiteralPath $Python).ProviderPath
} else {
    $Python = (Get-Command -Name $Python -CommandType Application -ErrorAction Stop).Source
}

$profile = Join-Path $env:TEMP 'SlowlyHealth-P05\preview'
& $Python (Join-Path $PSScriptRoot 'desktop.py') '--data-dir' $profile '--no-update-check'
exit $LASTEXITCODE

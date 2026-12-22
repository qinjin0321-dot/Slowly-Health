param(
    [string]$Python = 'python',
    [string]$DistPath = 'dist\P02',
    [string]$WorkPath = 'build\P02',
    [string]$Version,
    [string]$PublicKeyFile = 'desktop_release_keys.json',
    [string]$RuntimeHook
)

$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    if (-not $PSBoundParameters.ContainsKey('Version')) {
        $Version = & $Python -c 'from desktop_build import DESKTOP_VERSION; print(DESKTOP_VERSION)'
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
    if ($Version -cnotmatch '\A(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}\z') {
        throw 'Use a numeric desktop version such as 2.4.0.'
    }
    $metaDir = Join-Path (New-Item -ItemType Directory -Force -Path $WorkPath).FullName 'metadata'
    New-Item -ItemType Directory -Force -Path $metaDir | Out-Null
    $metadata = Join-Path $metaDir 'desktop-build.json'
    [IO.File]::WriteAllText($metadata, (@{ version = $Version } | ConvertTo-Json -Compress))
    $icon = Join-Path $PSScriptRoot 'installer/SlowlyHealth.ico'

    $options = @('--noconfirm', '--onefile', '--windowed', '--distpath', $DistPath,
        '--workpath', $WorkPath, '--specpath', $metaDir, '--name', 'SlowlyHealth',
        '--icon', $icon, '--add-data', "${icon}:installer",
        '--add-data', "$(Join-Path $PSScriptRoot 'app/index.html'):app",
        '--add-data', "$(Join-Path $PSScriptRoot 'app/timer-float.html'):app",
        '--add-data', "$(Join-Path $PSScriptRoot 'app/health-workbench.js'):app",
        '--add-data', "$(Join-Path $PSScriptRoot 'app/health-workbench.css'):app",
        '--add-data', "$(Join-Path $PSScriptRoot 'app/health-reports.js'):app",
        '--add-data', "$(Join-Path $PSScriptRoot 'app/daily-plan.js'):app",
        '--add-data', "$(Join-Path $PSScriptRoot 'app/daily-plan.css'):app",
        '--add-data', "$(Join-Path $PSScriptRoot 'app/vendor'):app/vendor", '--add-data', "${metadata}:.")
    if (Test-Path -LiteralPath $PublicKeyFile -PathType Leaf) {
        $keys = Join-Path $metaDir 'desktop_release_keys.json'
        Copy-Item -LiteralPath $PublicKeyFile -Destination $keys -Force
        $options += @('--add-data', "${keys}:.")
    } elseif ($PSBoundParameters.ContainsKey('PublicKeyFile')) {
        throw 'The requested public signing-key file could not be found.'
    }
    if ($RuntimeHook) {
        $options += @('--runtime-hook', (Get-Item -LiteralPath $RuntimeHook).FullName)
    }
    & $Python -m PyInstaller @options (Join-Path $PSScriptRoot 'desktop.py')
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    Write-Output (Get-Item -LiteralPath (Join-Path $DistPath 'SlowlyHealth.exe')).FullName
} finally {
    Pop-Location
}

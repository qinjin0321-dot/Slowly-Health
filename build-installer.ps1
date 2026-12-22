param(
    [Parameter(Mandatory)] [Alias('ApplicationExe')] [string] $Executable,
    [Parameter(Mandatory)] [string] $Version,
    [Parameter(Mandatory)] [string] $OutputDirectory,
    [string] $Compiler,
    [string] $ExpectedSha256,
    [switch] $TestInstall,
    [switch] $TestMissingWebView2
)

$ErrorActionPreference = 'Stop'
if ($Version -cnotmatch '\A(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){2}\z' -or
    @($Version.Split('.') | Where-Object { [int] $_ -gt 65535 }).Count) {
    throw 'Use a three-part version number with each component between 0 and 65535.'
}
if ($TestMissingWebView2 -and -not $TestInstall) {
    throw 'TestMissingWebView2 requires TestInstall.'
}

$application = Get-Item -LiteralPath $Executable
if ($application.PSIsContainer -or $application.Name -cne 'SlowlyHealth.exe') {
    throw 'The input must be a SlowlyHealth.exe application file.'
}
$stream = [IO.File]::OpenRead($application.FullName)
try {
    $reader = [IO.BinaryReader]::new($stream)
    if ($stream.Length -lt 64 -or $reader.ReadUInt16() -ne 0x5a4d) {
        throw 'The application is not a Windows executable.'
    }
    $stream.Position = 60
    $headerOffset = $reader.ReadUInt32()
    if ($headerOffset -lt 64 -or $headerOffset -gt ($stream.Length - 6)) {
        throw 'Invalid Windows executable header.'
    }
    $stream.Position = $headerOffset
    if ($reader.ReadUInt32() -ne 0x4550 -or $reader.ReadUInt16() -ne 0x8664) {
        throw 'The installer requires an x64 Windows application.'
    }
} finally {
    $stream.Dispose()
}

$hash = (Get-FileHash -LiteralPath $application.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
if ($ExpectedSha256 -and $hash -ine $ExpectedSha256) {
    throw 'The application SHA-256 did not match the expected artifact.'
}

if (-not $Compiler) {
    $installedCompiler = Get-Command ISCC.exe -CommandType Application -ErrorAction SilentlyContinue
    if ($installedCompiler) {
        $Compiler = $installedCompiler.Source
    } else {
        $candidates = @(Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe';
            Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe';
            Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe')
        $Compiler = $candidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
    }
}
if (-not $Compiler) {
    throw 'Provide the path to a verified Inno Setup compiler with -Compiler.'
}
$compilerFile = Get-Item -LiteralPath $Compiler
if ($compilerFile.PSIsContainer -or $compilerFile.Name -ine 'ISCC.exe') {
    throw 'Compiler must point to the Inno Setup ISCC.exe file.'
}

$output = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDirectory)
[void][IO.Directory]::CreateDirectory($output)
$definition = Join-Path $PSScriptRoot 'installer\SlowlyHealth.iss'
$options = @('/Qp', "/O$output", "/DApplicationSource=$($application.FullName)",
    "/DApplicationVersion=$Version", "/DApplicationSha256=$hash")
$setupName = 'SlowlyHealth-Setup.exe'
if ($TestInstall) {
    $options += '/DTestInstall=1'
    $setupName = 'SlowlyHealth-Setup-QA.exe'
}
if ($TestMissingWebView2) {
    $options += '/DTestMissingWebView2=1'
    $setupName = 'SlowlyHealth-Setup-QA-MissingWebView2.exe'
}
& $compilerFile.FullName @options $definition | ForEach-Object { Write-Host $_ }
if ($LASTEXITCODE -ne 0) { throw "Inno Setup compilation failed with exit code $LASTEXITCODE." }
Get-Item -LiteralPath (Join-Path $output $setupName) | Select-Object -ExpandProperty FullName

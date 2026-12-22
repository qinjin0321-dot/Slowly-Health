#requires -Version 7.0
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$WorkDirectory,
    [string]$InstallerPath
)

$ErrorActionPreference = 'Stop'
$version = '6.7.4'
$url = 'https://github.com/jrsoftware/issrc/releases/download/is-6_7_4/innosetup-6.7.4.exe'
$expectedDigest = 'a549929319f9120716677c685535ca4671e4b937b5fdc87e2585f32d8eb30e8c'

# A fresh extraction directory avoids reusing a compiler or supporting DLL from a previous build.
$root = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($WorkDirectory)
$session = Join-Path $root "inno-$version-$([guid]::NewGuid().ToString('N'))"
[void][IO.Directory]::CreateDirectory($session)
$download = Join-Path $session "innosetup-$version.exe"
if ($InstallerPath) {
    Copy-Item -LiteralPath (Resolve-Path -LiteralPath $InstallerPath).ProviderPath -Destination $download
} else {
    Invoke-WebRequest -Uri $url -OutFile $download -TimeoutSec 90
}

$digest = (Get-FileHash -LiteralPath $download -Algorithm SHA256).Hash.ToLowerInvariant()
if ($digest -cne $expectedDigest) { throw 'Inno Setup compiler installer did not match the pinned upstream SHA-256.' }
$signature = Get-AuthenticodeSignature -LiteralPath $download
if ($signature.Status -ne 'Valid' -or $null -eq $signature.SignerCertificate -or
    $signature.SignerCertificate.GetNameInfo([Security.Cryptography.X509Certificates.X509NameType]::SimpleName, $false) -cne 'Pyrsys B.V.') {
    throw "Inno Setup compiler installer did not pass Windows publisher verification ($($signature.Status))."
}

$toolDirectory = Join-Path $session 'tool'
$arguments = @('/PORTABLE=1', '/CURRENTUSER', '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', "/DIR=`"$toolDirectory`"")
$process = Start-Process -FilePath $download -ArgumentList $arguments -WindowStyle Hidden -Wait -PassThru
if ($process.ExitCode -ne 0) { throw "Portable Inno Setup extraction failed (exit $($process.ExitCode))." }
$compiler = Get-Item -LiteralPath (Join-Path $toolDirectory 'ISCC.exe')
if ($compiler.PSIsContainer -or $compiler.Length -le 0) { throw 'The pinned Inno Setup distribution did not provide ISCC.exe.' }
$compiler.FullName

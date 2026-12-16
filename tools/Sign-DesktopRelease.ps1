#requires -Version 7.0
[CmdletBinding(DefaultParameterSetName = 'Local')]
param(
    [Parameter(Mandatory)][string]$Executable,
    [Parameter(Mandatory)][string]$Version,
    [Parameter(Mandatory, ParameterSetName = 'Local')][string]$EncryptedKey,
    [Parameter(Mandatory, ParameterSetName = 'GitHub')][switch]$GitHubSecret,
    [string]$ArchivePython = 'python'
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'DesktopSigning.Common.ps1')
Initialize-DesktopSigningTypes

$secretPem = $null
if ($GitHubSecret) {
    $secretPem = $env:DESKTOP_SIGNING_KEY_PEM
    Remove-Item Env:DESKTOP_SIGNING_KEY_PEM -ErrorAction SilentlyContinue
    if ([string]::IsNullOrWhiteSpace($secretPem)) { throw '发布环境尚未设置桌面签名密钥。' }
}

$exe = (Resolve-Path -LiteralPath $Executable).ProviderPath
$signaturePath = $exe + '.sig'
if (Test-Path -LiteralPath $signaturePath) { throw '签名附件已存在，拒绝覆盖。' }
$metadataArguments = @((Join-Path $PSScriptRoot 'desktop_release_artifact.py'), $exe, $Version)
if ($GitHubSecret) {
    $metadataArguments += @('--production-public-keys', (Join-Path $PSScriptRoot '..\desktop_release_keys.json'))
}
$metadataJson = & $ArchivePython -X utf8 @metadataArguments
if ($LASTEXITCODE -ne 0) { throw '桌面构建文件未通过版本、公钥配置或 PE 检查。' }
$metadata = $metadataJson | ConvertFrom-Json
$rsa = [System.Security.Cryptography.RSA]::Create()
$raw = $null
try {
    if ($GitHubSecret) {
        [SlowlyDesktopSigning]::ImportPkcs8Pem($rsa, $secretPem)
        $secretPem = $null
    } else {
        Add-Type -AssemblyName System.Security.Cryptography.ProtectedData
        $keyPath = Resolve-DesktopPrivateKeyPath $EncryptedKey
        $raw = [System.Security.Cryptography.ProtectedData]::Unprotect(
            [IO.File]::ReadAllBytes($keyPath), (Get-DesktopSigningEntropy),
            [System.Security.Cryptography.DataProtectionScope]::CurrentUser)
        [SlowlyDesktopSigning]::ImportPkcs8($rsa, $raw)
    }
    $public = ConvertTo-DesktopPublicKey $rsa
    $matchingKey = @($metadata.keys | Where-Object { $_.exponent -ceq $public.exponent -and $_.modulus -ceq $public.modulus })
    if ($matchingKey.Count -eq 0) { throw '签名密钥与候选 EXE 内嵌的可信公钥不一致。' }
    $payload = "SlowlyHealth Windows release v1`nqinjin0321-dot/Slowly-Health`n$Version`nSlowlyHealth.exe`n$($metadata.size)`n$($metadata.digest)`n"
    $bytes = [Text.Encoding]::ASCII.GetBytes($payload)
    $sha256 = [System.Security.Cryptography.HashAlgorithmName]::SHA256
    $padding = [System.Security.Cryptography.RSASignaturePadding]::Pkcs1
    $signature = $rsa.SignData($bytes, $sha256, $padding)
    if (-not $rsa.VerifyData($bytes, $signature, $sha256, $padding)) { throw '新签名自检失败。' }
    Write-NewDesktopSigningFile $signaturePath $signature
} finally {
    if ($null -ne $raw) { [Array]::Clear($raw, 0, $raw.Length) }
    $rsa.Dispose()
}
Write-Output ([ordered]@{ version = $Version; size = $metadata.size; sha256 = $metadata.digest; signature = [IO.Path]::GetFileName($signaturePath) } | ConvertTo-Json -Compress)

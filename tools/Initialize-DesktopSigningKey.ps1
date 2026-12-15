#requires -Version 7.0
param(
    [Parameter(Mandatory)][string]$EncryptedKey,
    [Parameter(Mandatory)][string]$PublicKeyFile,
    [ValidateSet(2048, 3072, 4096)][int]$KeySize = 3072
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'DesktopSigning.Common.ps1')
if (-not $IsWindows) { throw '密钥初始化需要 Windows DPAPI。' }
Add-Type -AssemblyName System.Security.Cryptography.ProtectedData
$encryptedPath = Resolve-DesktopPrivateKeyPath $EncryptedKey
$publicPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($PublicKeyFile)
if ([string]::Equals($encryptedPath, $publicPath, [StringComparison]::OrdinalIgnoreCase) -or
    (Test-Path -LiteralPath $encryptedPath) -or (Test-Path -LiteralPath $publicPath)) {
    throw '输出路径冲突或文件已存在。请保留现有密钥并指定新的路径。'
}
[IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($encryptedPath)) | Out-Null
$encryptedPath = Resolve-DesktopPrivateKeyPath $encryptedPath
if (-not (Test-Path -LiteralPath ([IO.Path]::GetDirectoryName($publicPath)) -PathType Container)) {
    throw '请先创建公钥配置所在目录。'
}
$rsa = [System.Security.Cryptography.RSA]::Create($KeySize)
$raw = $null
try {
    $raw = $rsa.ExportPkcs8PrivateKey()
    $protected = [System.Security.Cryptography.ProtectedData]::Protect(
        $raw, (Get-DesktopSigningEntropy), [System.Security.Cryptography.DataProtectionScope]::CurrentUser)
    Write-NewDesktopSigningFile $encryptedPath $protected
    $public = [ordered]@{ schema = 1; keys = @((ConvertTo-DesktopPublicKey $rsa)) }
    $encoded = [Text.UTF8Encoding]::new($false).GetBytes((($public | ConvertTo-Json -Depth 4) + "`n"))
    Write-NewDesktopSigningFile $publicPath $encoded
} finally {
    if ($null -ne $raw) { [Array]::Clear($raw, 0, $raw.Length) }
    $rsa.Dispose()
}
Write-Output '已保存 Windows 当前用户可解密的加密签名密钥及可公开的公钥配置。'

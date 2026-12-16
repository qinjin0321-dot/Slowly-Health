# Shared cryptography and local filesystem handling for desktop release signing.

function ConvertTo-DesktopPublicKey([System.Security.Cryptography.RSA]$Key) {
    $parameters = $Key.ExportParameters($false)
    return [ordered]@{
        exponent = [BitConverter]::ToString($parameters.Exponent).Replace('-', '').ToLowerInvariant()
        modulus = [BitConverter]::ToString($parameters.Modulus).Replace('-', '').ToLowerInvariant()
    }
}

function Write-NewDesktopSigningFile([string]$Path, [byte[]]$Bytes) {
    $stream = [IO.File]::Open($Path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    try {
        $stream.Write($Bytes, 0, $Bytes.Length)
        $stream.Flush($true)
    } finally {
        $stream.Dispose()
    }
}

function Resolve-DesktopPrivateKeyPath([string]$Path) {
    $full = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Path)
    $full = [IO.Path]::GetFullPath($full)
    $here = [IO.DirectoryInfo]::new([IO.Path]::GetDirectoryName($full))
    while ($null -ne $here) {
        if ($here.Exists -and (($here.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            (Test-Path -LiteralPath (Join-Path $here.FullName '.git')))) {
            throw '请将加密私钥保存在仓库之外的普通本地目录。'
        }
        $here = $here.Parent
    }
    $inRepository = [IO.Path]::GetRelativePath((Join-Path $PSScriptRoot '..'), $full)
    if (-not $inRepository.StartsWith('..' + [IO.Path]::DirectorySeparatorChar) -and
        -not [IO.Path]::IsPathRooted($inRepository)) {
        throw '请在工作区之外保存加密私钥。'
    }
    if (Test-Path -LiteralPath $full) {
        $existing = Get-Item -LiteralPath $full -Force
        if ($existing.PSIsContainer -or ($existing.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw '加密私钥必须是普通文件。'
        }
    }
    return $full
}

function Get-DesktopSigningEntropy {
    return ,([Text.Encoding]::ASCII.GetBytes('SlowlyHealth desktop release key v1'))
}

function Initialize-DesktopSigningTypes {
    if (-not $IsWindows) { throw '桌面签名工具需要 Windows 上的 PowerShell 7。' }
    if (-not ('SlowlyDesktopSigning' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.Security.Cryptography;

public static class SlowlyDesktopSigning {
    public static void ImportPkcs8(RSA key, byte[] data) {
        key.ImportPkcs8PrivateKey(data, out int read);
        if (read != data.Length) throw new CryptographicException("附带无效签名密钥内容。");
    }

    public static void ImportPkcs8Pem(RSA key, string pem) {
        const string header = "-----BEGIN PRIVATE KEY-----";
        const string footer = "-----END PRIVATE KEY-----";
        string value = pem.Trim();
        if (!value.StartsWith(header, StringComparison.Ordinal) || !value.EndsWith(footer, StringComparison.Ordinal))
            throw new CryptographicException("签名密钥必须为 PEM 格式的 RSA PKCS#8 私钥。");
        byte[] data = Convert.FromBase64String(value.Substring(header.Length, value.Length - header.Length - footer.Length));
        try { ImportPkcs8(key, data); }
        finally { CryptographicOperations.ZeroMemory(data); }
    }
}
'@
    }
}

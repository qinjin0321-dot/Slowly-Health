#requires -Version 7.2
# Owner operation. This command writes to the GitHub environment when invoked.
param([Parameter(Mandatory)][string]$EncryptedKey)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'DesktopSigning.Common.ps1')
if (-not $IsWindows) { throw '需要能读取发布密钥的 Windows 用户。' }
Add-Type -AssemblyName System.Security.Cryptography.ProtectedData

$repo = 'qinjin0321-dot/Slowly-Health'
$environmentName = 'desktop-production'
$secretName = 'DESKTOP_SIGNING_KEY_PEM'
$gh = (Get-Command gh -CommandType Application).Source
$encryptedPath = Resolve-DesktopPrivateKeyPath $EncryptedKey
$publicPath = Join-Path $PSScriptRoot '..\desktop_release_keys.json'
$publicConfig = Get-Content -LiteralPath $publicPath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($publicConfig.schema -ne 1 -or -not $publicConfig.keys) {
    throw '正式桌面公钥配置为空或不正确。'
}

$remote = & $gh api "repos/$repo/environments/$environmentName"
if ($LASTEXITCODE -ne 0) { throw '无法核对 GitHub 发布环境。' }
$review = @((($remote | ConvertFrom-Json).protection_rules) |
    Where-Object { $_.type -eq 'required_reviewers' -and $_.reviewers.Count -gt 0 })
if ($review.Count -eq 0) { throw '发布环境需要配置审批人。' }
$present = & $gh secret list --repo $repo --env $environmentName --json name
if ($LASTEXITCODE -ne 0) { throw '无法确认现有签名密钥状态。' }
if (@(($present | ConvertFrom-Json) | Where-Object { $_.name -eq $secretName }).Count -gt 0) {
    throw '正式签名密钥已经存在。请通过单独批准的轮换流程更换。'
}

$rsa = [System.Security.Cryptography.RSA]::Create()
$raw = $null
try {
    $raw = [System.Security.Cryptography.ProtectedData]::Unprotect(
        [IO.File]::ReadAllBytes($encryptedPath), (Get-DesktopSigningEntropy),
        [System.Security.Cryptography.DataProtectionScope]::CurrentUser)
    if (-not ('SlowlyDesktopSigning' -as [type])) { Initialize-DesktopSigningTypes }
    [SlowlyDesktopSigning]::ImportPkcs8($rsa, $raw)
    $public = ConvertTo-DesktopPublicKey $rsa
    if (@($publicConfig.keys | Where-Object { $_.exponent -ceq $public.exponent -and $_.modulus -ceq $public.modulus }).Count -eq 0) {
        throw '该密钥与仓库的正式公钥不同。'
    }
    $start = [Diagnostics.ProcessStartInfo]::new($gh)
    $start.UseShellExecute = $false
    $start.RedirectStandardInput = $true
    foreach ($arg in @('secret', 'set', $secretName, '--repo', $repo, '--env', $environmentName)) {
        $start.ArgumentList.Add($arg)
    }
    $process = [Diagnostics.Process]::Start($start)
    try {
        # Pass PEM over the child process pipe only. Preserve no plaintext file,
        # command-line value, environment variable, or PowerShell pipeline result.
        $process.StandardInput.Write($rsa.ExportPkcs8PrivateKeyPem())
        $process.StandardInput.Close()
        $process.WaitForExit()
        if ($process.ExitCode -ne 0) { throw '写入发布环境密钥失败。请核对 GitHub 环境后再试。' }
    } finally {
        $process.Dispose()
    }
} finally {
    if ($null -ne $raw) { [Array]::Clear($raw, 0, $raw.Length) }
    $rsa.Dispose()
}
Write-Output '已在受保护的桌面发布环境配置签名密钥。'

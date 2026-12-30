#requires -Version 7.0
[CmdletBinding(DefaultParameterSetName = 'Workflow')]
param(
    [Parameter(Mandatory)][string]$Tag,
    [Parameter(Mandatory)][string]$ArtifactDirectory,
    [Parameter(Mandatory, ParameterSetName = 'Workflow')][switch]$Workflow,
    [Parameter(Mandatory, ParameterSetName = 'Fixture')][string]$ReleaseJson,
    [Parameter(Mandatory, ParameterSetName = 'Fixture')][string]$OutputFile,
    [Parameter(ParameterSetName = 'Fixture')][string]$PublicKeys = (Join-Path $PSScriptRoot '..\desktop_release_keys.json'),
    [string]$Python = 'python'
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'DesktopSigning.Common.ps1')
Initialize-DesktopSigningTypes

$repository = 'qinjin0321-dot/Slowly-Health'
$branch = 'desktop-updates'
$indexName = 'latest-desktop.json'
$indexRef = "refs/heads/$branch"
$releaseRoot = "https://github.com/$repository/releases"
$versionPattern = '(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}'
$tagPattern = "\Adesktop-v($versionPattern)\z"
$utf8 = [Text.UTF8Encoding]::new($false, $true)
$signingContext = "SlowlyHealth desktop update index v1`n"

function Invoke-DesktopGitHubApi {
    param([string]$Endpoint, [string]$Method = 'GET', [System.Collections.IDictionary]$Body)
    $resource = "repos/$repository"
    if ($Endpoint) { $resource += "/$Endpoint" }
    if ($null -eq $Body) {
        $reply = & gh api $resource
    } else {
        $reply = $Body | ConvertTo-Json -Depth 8 -Compress |
            & gh api --method $Method $resource --input -
    }
    if ($LASTEXITCODE -ne 0) { throw "GitHub request failed ($Method $Endpoint)." }
    return ($reply | ConvertFrom-Json -AsHashtable -NoEnumerate)
}

function Confirm-DesktopIndexSignature([string]$Envelope) {
    $parser = @'
import sys
from pathlib import Path
from desktop_build import read_keys
from desktop_update_manifest import read_desktop_manifest

keys = read_keys(Path(sys.argv[1]))
_, _, version = read_desktop_manifest(sys.stdin.buffer.read(), keys)
print(version)
'@
    $version = $Envelope | & $Python -X utf8 -c $parser $PublicKeys
    if ($LASTEXITCODE -ne 0 -or $version -cnotmatch "\A$versionPattern\z") {
        throw 'The desktop index did not pass the pinned application verifier.'
    }
    return $version
}

function Confirm-DesktopReleaseSignature([string]$Version) {
    $parser = @'
import sys
from pathlib import Path
from desktop_build import read_keys
from desktop_update import EXE_NAME, SIGNATURE_NAME, signed_payload, verify_signature
from tools.desktop_release_artifact import read_artifact

folder, version, public_keys = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
artifact = read_artifact(folder / EXE_NAME, version, production_public_keys=public_keys)
signature = (folder / SIGNATURE_NAME).read_bytes()
if not verify_signature(signed_payload(version, artifact['size'], artifact['digest']), signature,
                        read_keys(public_keys)):
    raise SystemExit('The original release EXE did not pass signature verification.')
'@
    & $Python -X utf8 -c $parser $ArtifactDirectory $Version $PublicKeys
    if ($LASTEXITCODE -ne 0) { throw 'The public release did not pass EXE trust validation.' }
}

function Update-DesktopIndexBranch([string]$Envelope, [string]$Version) {
    $references = Invoke-DesktopGitHubApi "git/matching-refs/heads/$branch"
    $exact = @($references | Where-Object { $_.ref -ceq $indexRef })
    $parents = @()
    if ($exact.Count -gt 0) {
        if ($exact.Count -ne 1 -or $exact[0].object.type -cne 'commit' -or
            $exact[0].object.sha -cnotmatch '\A[a-f0-9]{40}\z') {
            throw 'The desktop update branch has an unexpected reference.'
        }
        $previousCommit = $exact[0].object.sha
        $previousIndex = Invoke-DesktopGitHubApi "contents/$($indexName)?ref=$previousCommit"
        if ($previousIndex.type -cne 'file' -or $previousIndex.encoding -cne 'base64' -or
            $previousIndex.size -le 0 -or $previousIndex.size -gt 32KB) {
            throw 'The existing desktop update index has invalid metadata.'
        }
        $previousEnvelope = $utf8.GetString([Convert]::FromBase64String($previousIndex.content))
        $previousVersion = Confirm-DesktopIndexSignature $previousEnvelope
        if ([version]$previousVersion -gt [version]$Version) { throw 'Refusing to downgrade the desktop index.' }
        if ($previousVersion -ceq $Version) {
            if ($previousEnvelope.Trim() -cne $Envelope.Trim()) { throw 'This desktop version already has a different index.' }
            return
        }
        $parents = @($previousCommit)
    }

    $treeRequest = @{
        tree = @(@{path = $indexName; mode = '100644'; type = 'blob'; content = $Envelope + "`n"})
    }
    if ($parents.Count) {
        $head = Invoke-DesktopGitHubApi "git/commits/$($parents[0])"
        if ($head.tree.sha -cnotmatch '\A[a-f0-9]{40}\z') { throw 'GitHub did not return the desktop index branch tree.' }
        $treeRequest['base_tree'] = $head.tree.sha
    }
    $tree = Invoke-DesktopGitHubApi 'git/trees' 'POST' $treeRequest
    if ($tree.sha -cnotmatch '\A[a-f0-9]{40}\z') { throw 'GitHub did not create an index tree.' }
    $commit = Invoke-DesktopGitHubApi 'git/commits' 'POST' @{
        message = "Update Windows desktop index to $Version"; tree = $tree.sha; parents = $parents
    }
    if ($commit.sha -cnotmatch '\A[a-f0-9]{40}\z') { throw 'GitHub did not create an index commit.' }
    if ($parents.Count -eq 0) {
        $updated = Invoke-DesktopGitHubApi 'git/refs' 'POST' @{ref = $indexRef; sha = $commit.sha}
    } else {
        $updated = Invoke-DesktopGitHubApi "git/refs/heads/$branch" 'PATCH' @{sha = $commit.sha; force = $false}
    }
    if ($updated.ref -cne $indexRef -or $updated.object.sha -cne $commit.sha) {
        throw 'GitHub did not confirm the new desktop index reference.'
    }
}

if ($Tag -cnotmatch $tagPattern) { throw 'The desktop tag must be a stable version.' }
$version = $Matches[1]
if ($Workflow -and $env:GITHUB_REPOSITORY -cne $repository) { throw 'Unexpected desktop release repository.' }
$secret = $env:DESKTOP_SIGNING_KEY_PEM
Remove-Item Env:DESKTOP_SIGNING_KEY_PEM -ErrorAction SilentlyContinue
if ([string]::IsNullOrWhiteSpace($secret)) { throw 'No desktop index signing key was configured.' }

if ($Workflow) {
    $repo = Invoke-DesktopGitHubApi
    if ($repo.full_name -cne $repository -or $repo.private -isnot [bool] -or $repo.private) {
        throw 'The desktop update index must be served from the expected public repository.'
    }
    $release = Invoke-DesktopGitHubApi "releases/tags/$Tag"
} else {
    $release = Get-Content -LiteralPath $ReleaseJson -Raw -Encoding utf8 | ConvertFrom-Json -AsHashtable
}
if ($release.tag_name -cne $Tag -or $release.draft -isnot [bool] -or $release.draft -or
    $release.prerelease -isnot [bool] -or $release.prerelease -or
    $release.html_url -cne "$releaseRoot/tag/$Tag" -or -not $release.published_at -or $release.assets.Count -ne 3) {
    throw 'GitHub has not confirmed the expected public stable desktop release.'
}
$publishedAt = ([DateTimeOffset]$release.published_at).ToUniversalTime().ToString(
    "yyyy-MM-dd'T'HH:mm:ss'Z'", [Globalization.CultureInfo]::InvariantCulture)
$notes = [string]$release.body
if ($notes.Length -gt 4000) {
    $limit = if ([char]::IsHighSurrogate($notes[3999])) { 3999 } else { 4000 }
    $notes = $notes.Substring(0, $limit)
}
$assetLimits = [ordered]@{'SlowlyHealth.exe' = 256MB; 'SlowlyHealth.exe.sig' = 1024; 'SlowlyHealth-Setup.exe' = 256MB}
$assets = foreach ($name in $assetLimits.Keys) {
    $file = Get-Item -LiteralPath (Join-Path $ArtifactDirectory $name)
    $matching = @($release.assets | Where-Object { $_.name -ceq $name })
    $asset = $matching[0]
    $expectedUrl = "$releaseRoot/download/$Tag/$name"
    $digest = 'sha256:' + (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($matching.Count -ne 1 -or $asset.state -cne 'uploaded' -or $asset.browser_download_url -cne $expectedUrl -or
        $file.Length -le 0 -or $file.Length -gt $assetLimits[$name] -or
        $asset.size -ne $file.Length -or $asset.digest -cne $digest) {
        throw "Public desktop asset verification failed for $name."
    }
    [ordered]@{name = $name; state = 'uploaded'; browser_download_url = $expectedUrl; digest = $digest; size = $file.Length}
}
if ($Workflow) { Confirm-DesktopReleaseSignature $version }

$manifest = [ordered]@{
    schema = 1; channel = 'windows-desktop'; version = $version; publishedAt = $publishedAt
    notes = $notes; releaseUrl = $release.html_url; assets = @($assets)
}
$payloadText = $manifest | ConvertTo-Json -Depth 6 -Compress
$payload = $utf8.GetBytes($payloadText)
$signingBytes = $utf8.GetBytes($signingContext + $payloadText)
$rsa = [System.Security.Cryptography.RSA]::Create()
try {
    [SlowlyDesktopSigning]::ImportPkcs8Pem($rsa, $secret)
    $secret = $null
    $signature = $rsa.SignData($signingBytes, [System.Security.Cryptography.HashAlgorithmName]::SHA256,
        [System.Security.Cryptography.RSASignaturePadding]::Pkcs1)
} finally {
    $rsa.Dispose()
}
$envelope = [ordered]@{
    payload = [Convert]::ToBase64String($payload)
    signature = [Convert]::ToBase64String($signature)
} | ConvertTo-Json -Compress

if ((Confirm-DesktopIndexSignature $envelope) -cne $version) { throw 'Signed desktop index version mismatch.' }
if ($Workflow) {
    Update-DesktopIndexBranch $envelope $version
} else {
    Write-NewDesktopSigningFile $OutputFile ($utf8.GetBytes($envelope + "`n"))
}
Write-Output "Verified Windows desktop index $version."

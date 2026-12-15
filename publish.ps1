$ErrorActionPreference = 'Stop'
$repo = 'qinjin0321-dot/Slowly-Health'
$root = $PSScriptRoot
function Run($exe, [string[]]$argv) { & $exe @argv; if ($LASTEXITCODE -ne 0) { throw "$exe failed ($LASTEXITCODE)" } }
Get-Command git,gh -ErrorAction Stop | Out-Null
Run gh @('auth','status')
$work = Join-Path ([IO.Path]::GetTempPath()) ('slowly-publish-' + [guid]::NewGuid())
Run git @('clone',"https://github.com/$repo.git",$work)
Push-Location $work
try {
  $paths = @('.gitignore','README.md','CHANGELOG.md','Start.bat','Rollback.bat','launcher.py','app/index.html','tests/test_http.py','tests/test_launcher.py','.github/workflows/release.yml','publish.ps1','Publish.bat')
  foreach ($p in $paths) { $dest=Join-Path $work $p; New-Item -ItemType Directory -Force (Split-Path $dest) | Out-Null; Copy-Item -LiteralPath (Join-Path $root $p) -Destination $dest -Force }
  Run py @('-3','-m','unittest','discover','-s','tests','-v')
  Run git (@('add','--')+$paths)
  & git diff --cached --quiet
  if ($LASTEXITCODE -eq 1) { Run git @('commit','-m','Publish Slowly Health V2.3.0 source') } elseif ($LASTEXITCODE -ne 0) { throw 'git diff failed' }
  Run git @('push','origin','HEAD:main')
  # Publish using the existing tag-triggered workflow. No duplicate manual release.
  & git ls-remote --exit-code --tags origin refs/tags/v2.3.0 | Out-Null
  if ($LASTEXITCODE -eq 2) { Run git @('tag','v2.3.0'); Run git @('push','origin','refs/tags/v2.3.0') } elseif ($LASTEXITCODE -ne 0) { throw 'Tag lookup failed' } else { Write-Host 'Tag already exists; not replacing it.' }
  Write-Host "Source pushed. Verify release workflow at https://github.com/$repo/actions"
  Write-Host "Release page: https://github.com/$repo/releases/tag/v2.3.0"
} finally { Pop-Location; Write-Host "Temporary checkout retained at $work" }

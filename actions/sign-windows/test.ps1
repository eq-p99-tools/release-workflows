$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$check = Join-Path $PSScriptRoot 'check.ps1'
$root = New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid()))
function Assert-Rejected([scriptblock]$Action, [string]$Expected) {
    try { & $Action } catch {
        if ($_.Exception.Message -notlike "*$Expected*") { throw }
        return
    }
    throw "Did not reject $Expected"
}
try {
    $env:GITHUB_EVENT_NAME='push'
    $env:GITHUB_REF='refs/tags/v1.0.2-rc.1'
    $env:RUNNER_TEMP=$root.FullName
    $env:GITHUB_WORKSPACE=$root.FullName
    $env:GITHUB_OUTPUT=Join-Path $root 'outputs'
    $env:AZURE_SIGNING_ENDPOINT='https://eus.codesigning.azure.net'
    $env:AZURE_SIGNING_ACCOUNT='example'
    $env:AZURE_SIGNING_PROFILE='public-1'
    $env:AZURE_CLIENT_ID=$env:AZURE_TENANT_ID=$env:AZURE_SUBSCRIPTION_ID=[guid]::NewGuid().ToString()
    $exe=Join-Path $root 'Example App.exe'
    # A synthetic unsigned PE. Never execute it or request a signature.
    $src=Join-Path $root 'dummy.cs'
    Set-Content -LiteralPath $src -Value 'class Dummy { static void Main() {} }'
    & "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:exe "/out:$exe" $src
    if ($LASTEXITCODE) { throw 'Cannot build unsigned fixture' }
    & $check -File $exe -Before
    $output=Get-Content -LiteralPath $env:GITHUB_OUTPUT
    $hash=(Get-FileHash -LiteralPath $exe).Hash
    if ($output.Count -ne 2 -or $output[0] -cne "path=$exe" -or $output[1] -cne "sha256=$hash") {
        throw 'Preflight returned unexpected file metadata'
    }
    Assert-Rejected { & $check -File $exe -UnsignedHash $hash } 'newly signed'
    Assert-Rejected { & $check -File "$exe,$exe" -Before } 'absolute EXE'
    Assert-Rejected { & $check -File "$($exe):stream.exe" -Before } 'absolute EXE'
    Assert-Rejected { & $check -File "$env:WINDIR\System32\cmd.exe" -Before } 'disposable job'
    $env:AZURE_SIGNING_ENDPOINT='https://example.invalid'
    Assert-Rejected { & $check -File $exe -Before } 'profile settings'
    $env:GITHUB_REF='refs/heads/main'
    Assert-Rejected { & $check -File $exe -Before } 'release tag'
    $env:GITHUB_REF='refs/tags/v1.2.3'
    $env:GITHUB_EVENT_NAME='pull_request'
    Assert-Rejected { & $check -File $exe -Before } 'release tag'
    Write-Host 'Unsigned fixture and rejection checks passed'
} finally {
    # Delete only these known test files and their empty, generated directory.
    foreach ($leaf in 'dummy.cs','Example App.exe','outputs') {
        [IO.File]::Delete((Join-Path $root $leaf))
    }
    [IO.Directory]::Delete($root.FullName)
}

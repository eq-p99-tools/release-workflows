[CmdletBinding(DefaultParameterSetName='Before')]
param(
    [Parameter(Mandatory)][string]$File,
    [Parameter(Mandatory, ParameterSetName='Before')][switch]$Before,
    [Parameter(Mandatory, ParameterSetName='After')][ValidatePattern('^[a-fA-F0-9]{64}$')][string]$UnsignedHash
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if (!$IsWindows -or $env:GITHUB_EVENT_NAME -cne 'push' -or $env:GITHUB_REF -cnotmatch '^refs/tags/v[0-9]+\.[0-9]+\.[0-9]+(-rc\.[0-9]+)?$') {
    throw 'Only Windows release tag runs may sign'
}
if ($File -match '[,\r\n*?"<>|]' -or $File -notmatch '^[a-zA-Z]:[\\/][^:]+\.exe$') {
    throw 'Expected exactly one absolute EXE path'
}
$exe = Get-Item -LiteralPath $File -Force
if ($exe.PSIsContainer -or $exe.Length -lt 2) { throw 'Expected a nonempty executable' }
$allowed = @($env:RUNNER_TEMP, $env:GITHUB_WORKSPACE) | ForEach-Object {
    [IO.Path]::TrimEndingDirectorySeparator([IO.Path]::GetFullPath($_))
}
for ($item = $exe; $item.FullName -notin $allowed; ) {
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Links are forbidden' }
    $item = if ($item -is [IO.DirectoryInfo]) { $item.Parent } else { $item.Directory }
    if (!$item) { throw 'Expected a disposable job file' }
}
$hash = (Get-FileHash -LiteralPath $exe.FullName -Algorithm SHA256).Hash
$sig = Get-AuthenticodeSignature -LiteralPath $exe.FullName
if ($Before) {
    foreach ($key in 'AZURE_CLIENT_ID','AZURE_TENANT_ID','AZURE_SUBSCRIPTION_ID') {
        if ([Environment]::GetEnvironmentVariable($key) -notmatch '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$') {
            throw "Missing or invalid $key"
        }
    }
    if ($env:AZURE_SIGNING_ENDPOINT -cnotmatch '^https://[a-z0-9]+\.codesigning\.azure\.net/?$' -or
        $env:AZURE_SIGNING_ACCOUNT -notmatch '^[a-z0-9-]+$' -or
        $env:AZURE_SIGNING_PROFILE -notmatch '^[a-z0-9-]+$') { throw 'Invalid signing profile settings' }
    if ($sig.Status -ne 'NotSigned') { throw 'Expected an unsigned input' }
    $stream = [IO.File]::OpenRead($exe.FullName)
    try {
        if ($stream.ReadByte() -ne 77 -or $stream.ReadByte() -ne 90) { throw 'Missing executable header' }
    } finally { $stream.Dispose() }
    Add-Content -LiteralPath $env:GITHUB_OUTPUT -Value "path=$($exe.FullName)","sha256=$hash" -Encoding utf8
    return
}
if ($hash -eq $UnsignedHash -or $sig.Status -ne 'Valid' -or $sig.SignatureType -ne 'Authenticode' -or
    !$sig.SignerCertificate -or !$sig.TimeStamperCertificate) {
    throw 'Expected a newly signed executable with a valid Authenticode timestamp'
}
$kits = Join-Path ${env:ProgramFiles(x86)} 'Windows Kits\10\bin'
$tool = Get-ChildItem -Path "$kits\10.*\x64\signtool.exe" -File |
    Sort-Object { [version]$_.Directory.Parent.Name } -Descending | Select-Object -First 1
if (!$tool) { throw 'Windows SDK SignTool is required' }
& $tool.FullName verify /pa /all /tw /v $exe.FullName
if ($LASTEXITCODE -ne 0) { throw 'Windows SDK signature verification failed' }
Write-Host "Verified $($exe.Name) SHA256 $hash"

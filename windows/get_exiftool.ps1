# Downloads exiftool for Windows into the folder "exiftool" next to main.py.
# The npm registry keeps every version; exiftool.org only offers the latest.
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"    # makes the download much faster
$version = "13.69.0"
$sha256 = "b8317e9229eb48911d2eaf2fe56acac3bdd9c51cd08413c7c3078a5bb01bb663"

Set-Location "$PSScriptRoot\.."
$archive = New-TemporaryFile
Invoke-WebRequest -UseBasicParsing -OutFile $archive -Uri `
    "https://registry.npmjs.org/exiftool-vendored.exe/-/exiftool-vendored.exe-$version.tgz"
if ((Get-FileHash $archive -Algorithm SHA256).Hash -ne $sha256) {
    throw "The download of exiftool isn't what it should be."
}
Remove-Item exiftool -Recurse -Force -ErrorAction Ignore
New-Item exiftool -ItemType Directory | Out-Null
& "$env:SystemRoot\System32\tar.exe" -xzf $archive -C exiftool --strip-components=2 package/bin
if ($LASTEXITCODE) { throw "tar: $LASTEXITCODE" }
Remove-Item $archive
$found = & exiftool\exiftool.exe -ver
if ($LASTEXITCODE -or -not $found) { throw "exiftool doesn't start" }
"exiftool $found"

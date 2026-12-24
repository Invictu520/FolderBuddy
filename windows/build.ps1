# Builds dist\FolderBuddy-Setup.exe. Needs Windows with Python 3.12 or newer and
# Inno Setup 6; GitHub does the same in .github/workflows/windows-app.yml.
$ErrorActionPreference = "Stop"
Set-Location "$PSScriptRoot\.."

function Check($what) { if ($LASTEXITCODE) { throw "${what}: $LASTEXITCODE" } }

python -m pip install --quiet -r windows/requirements.txt
Check "pip"
& "$PSScriptRoot\get_exiftool.ps1"
Remove-Item build, dist -Recurse -Force -ErrorAction Ignore
python -m PyInstaller --noconfirm --log-level WARN windows/FolderBuddy.spec
Check "PyInstaller"

$version = (Select-String -Path app.py -Pattern '^__version__ = "(.+)"').Matches[0].Groups[1].Value
$compiler = @("${env:ProgramFiles(x86)}", $env:ProgramFiles, "$env:LOCALAPPDATA\Programs") |
    ForEach-Object { Join-Path $_ "Inno Setup 6\ISCC.exe" } |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $compiler) { throw "Inno Setup 6 is missing, see https://jrsoftware.org" }
& $compiler /Qp "/DVersion=$version" windows\FolderBuddy.iss
Check "Inno Setup"
Get-Item dist\FolderBuddy-Setup.exe | ForEach-Object {
    "{0}, {1:N0} MB" -f $_.Name, ($_.Length / 1MB)
}

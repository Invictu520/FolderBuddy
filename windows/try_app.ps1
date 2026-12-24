# Tries out the finished installer the way it will be used, with nothing around it
# but a bare Windows. Screenshots go to the folder "screenshots".
$ErrorActionPreference = "Stop"
Set-Location "$PSScriptRoot\.."
New-Item screenshots -ItemType Directory -Force | Out-Null
$work = Join-Path ([IO.Path]::GetTempPath()) "try-folderbuddy"
Remove-Item $work -Recurse -Force -ErrorAction Ignore
New-Item "$work\in" -ItemType Directory | Out-Null
$app = "$env:LOCALAPPDATA\Programs\FolderBuddy"
$exe = "$app\FolderBuddy.exe"
$env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"

function Assert($what, $true_or_not) { if (-not $true_or_not) { throw $what } }

function Run($file, $arguments) {
    # A program with a window has no console, so what it says goes to a file.
    $process = Start-Process $file $arguments -Wait -PassThru `
        -RedirectStandardOutput "$work\out.txt" -RedirectStandardError "$work\err.txt"
    Get-Content "$work\out.txt", "$work\err.txt" -Encoding UTF8
    Assert "$file ended with $($process.ExitCode)" ($process.ExitCode -eq 0)
}

function Screenshot($name) {
    Add-Type -AssemblyName System.Windows.Forms, System.Drawing
    $area = [Windows.Forms.SystemInformation]::VirtualScreen
    $picture = New-Object Drawing.Bitmap $area.Width, $area.Height
    [Drawing.Graphics]::FromImage($picture).CopyFromScreen($area.Location, [Drawing.Point]::Empty, $area.Size)
    $picture.Save("$PWD\screenshots\$name.png")
}

"== Installing"
Run "dist\FolderBuddy-Setup.exe" "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /TASKS=desktopicon"
$shortcuts = "$([Environment]::GetFolderPath('Programs'))\FolderBuddy.lnk",
             "$([Environment]::GetFolderPath('Desktop'))\FolderBuddy.lnk"
foreach ($file in @($exe) + $shortcuts) { Assert "$file is missing" (Test-Path $file) }
(Get-Item $exe).VersionInfo | Format-List ProductName, ProductVersion, FileDescription
"{0:N0} MB" -f ((Get-ChildItem $app -Recurse | Measure-Object Length -Sum).Sum / 1MB)

"== Is everything inside?"
Run $exe "--check"

"== Sorting real photos"
function Stamp($file, $date) {
    & exiftool\exiftool.exe -q -overwrite_original "-DateTimeOriginal=$date" $file
    Assert "exiftool: $LASTEXITCODE" ($LASTEXITCODE -eq 0)
}
Copy-Item pictures\leaf.jpg "$work\in\DSC00001.JPG"
Stamp "$work\in\DSC00001.JPG" "2026:03:08 10:00:00"
Copy-Item pictures\start_pc.jpg "$work\in\IMG_2.JPG"
Stamp "$work\in\IMG_2.JPG" "2025:12:24 18:00:00"
Copy-Item pictures\movie.jpg "$work\in\IMG-20250704-WA0001.jpg"      # no capture date
Run $exe @("--cli", "--source", "$work\in", "--dest", "$work\out", "--copy",
           "--month-style", "german", "--year-suffix", '""', "--quiet")
$found = Get-ChildItem "$work\out" -Recurse -File | Where-Object Name -NotLike ".*" |
    ForEach-Object { $_.FullName.Substring("$work\out\".Length) } | Sort-Object
$found
$expected = "2025\07_Juli\IMG-20250704-WA0001.jpg", "2025\12_Dezember\IMG_2.JPG",
            "2026\03_M$([char]0xE4)rz\DSC00001.JPG"
Assert "These are the wrong folders." (-not (Compare-Object $expected $found))

"== The window"
New-Item "$work\phone\DCIM" -ItemType Directory | Out-Null
Copy-Item "$work\in" "$work\phone\DCIM\Camera" -Recurse
$env:FOLDERBUDDY_FAKE_PHONE = "$work\phone"
$start = Get-Date
$main = Start-Process $exe -PassThru
do {
    Start-Sleep -Milliseconds 200
    $main.Refresh()
    Assert "The app has ended." (-not $main.HasExited)
    Assert "No window after a minute." (((Get-Date) - $start).TotalSeconds -lt 60)
} until ($main.MainWindowTitle -eq "FolderBuddy")
"up after {0:N1} s" -f ((Get-Date) - $start).TotalSeconds
Start-Sleep 5
Screenshot "W20 Die fertige App"
$all = @(Get-Process FolderBuddy)
"$($all.Count) processes, $([int](($all | Measure-Object WorkingSet64 -Sum).Sum / 1MB)) MB"
Assert "One helper for phones and one for cameras" ($all.Count -eq 3)
$second = Start-Process $exe -PassThru
Assert "The second start doesn't end." $second.WaitForExit(20000)
Assert "There are two of them now." (@(Get-Process FolderBuddy).Count -eq 3)
Assert "The window doesn't close." $main.CloseMainWindow()
Assert "The app doesn't end." $main.WaitForExit(20000)
Start-Sleep 3
Assert "Something is still running." (-not (Get-Process FolderBuddy -ErrorAction Ignore))
Get-Content "$env:APPDATA\FolderBuddy\folderbuddy.log" -Encoding UTF8 -Tail 8

"== Removing it"
Run "$app\unins000.exe" "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART"
Start-Sleep 5
foreach ($file in @($exe) + $shortcuts) { Assert "$file is still there" (-not (Test-Path $file)) }
"== All good"

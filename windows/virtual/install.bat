@echo off
rem Runs in the virtual Windows of try_phone.sh, at the end of its installation.
cd /d C:\OEM
rem The folder that both sides see. The network takes a moment to get going.
set SHARED=\\host.lan\Data
for /L %%i in (1,1,90) do (
    if exist \\host.lan\Data\phone.json goto found
    if exist Z:\phone.json (
        set SHARED=Z:\
        goto found
    )
    ping -n 3 127.0.0.1 > NUL
)
:found
echo Windows is up, the shared folder is %SHARED% > %SHARED%\progress.txt
ver >> %SHARED%\progress.txt
rem The phone is in Linux, and lives by the time there. Real ones have the local time.
tzutil /s UTC
powershell -NoProfile -Command "Set-SmbClientConfiguration -FileNotFoundCacheLifetime 0 -DirectoryCacheLifetime 0 -FileInfoCacheLifetime 0 -Force" >> %SHARED%\progress.txt 2>&1
python.exe /quiet InstallAllUsers=1 TargetDir=C:\Python Include_test=0 Include_doc=0 > NUL
C:\Python\python.exe -m pip install --quiet --no-index --find-links wheels PySide6-Essentials >> %SHARED%\progress.txt 2>&1
echo Python is ready >> %SHARED%\progress.txt
cd folderbuddy
C:\Python\python.exe -X faulthandler -X utf8 -u test_phone.py > %SHARED%\test.log 2>&1
echo %ERRORLEVEL% > %SHARED%\finished.txt

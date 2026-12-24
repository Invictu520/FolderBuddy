@echo off
rem Runs in the virtual Windows of try_phone.sh, at the end of its installation.
cd /d C:\OEM
set SHARED=\\host.lan\Data
echo Windows is up > %SHARED%\progress.txt
python.exe /quiet InstallAllUsers=1 TargetDir=C:\Python Include_test=0 Include_doc=0 > NUL
C:\Python\python.exe -m pip install --quiet --no-index --find-links wheels PySide6-Essentials >> %SHARED%\progress.txt 2>&1
echo Python is ready >> %SHARED%\progress.txt
cd folderbuddy
C:\Python\python.exe -X faulthandler -u test_phone.py > %SHARED%\test.log 2>&1
echo %ERRORLEVEL% > %SHARED%\finished.txt

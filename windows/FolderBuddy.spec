# PyInstaller recipe for FolderBuddy.exe, used by windows/build.ps1
import re
from pathlib import Path

from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct,
    VSVersionInfo)

ROOT = Path(SPECPATH).parent
VERSION = re.search(r'__version__ = "(.+?)"', (ROOT / "app.py").read_text("utf-8"))[1]
NUMBERS = tuple(int(n) for n in f"{VERSION}.0".split("."))

a = Analysis(
    [str(ROOT / "app.py")],
    pathex=[str(ROOT)],
    datas=[(str(ROOT / "pictures"), "pictures"),
           (str(ROOT / "exiftool"), "exiftool")],
    hiddenimports=["devices_windows", "system_windows", "wpd"],
    excludes=["tkinter", "tqdm", "numpy", "PIL", "PySide6.QtNetwork",
              "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtOpenGL"],
)
# A graphics card made of software, 20 MB. Our windows don't use one at all.
a.binaries = [b for b in a.binaries if Path(b[0]).name.lower() != "opengl32sw.dll"]
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, exclude_binaries=True, name="FolderBuddy", console=False,
    icon=str(ROOT / "pictures" / "icon.ico"),
    upx=False,      # virus scanners don't trust programs that unpack themselves
    # What Windows shows in the task manager and under "Eigenschaften"
    version=VSVersionInfo(
        ffi=FixedFileInfo(filevers=NUMBERS, prodvers=NUMBERS),
        kids=[StringFileInfo([StringTable("040704B0", [
                  StringStruct("ProductName", "FolderBuddy"),
                  StringStruct("FileDescription", "FolderBuddy"),
                  StringStruct("CompanyName", "Invictu520"),
                  StringStruct("FileVersion", VERSION),
                  StringStruct("ProductVersion", VERSION),
                  StringStruct("OriginalFilename", "FolderBuddy.exe")])]),
              VarFileInfo([VarStruct("Translation", [0x0407, 1200])])]),
)
COLLECT(exe, a.binaries, a.datas, name="FolderBuddy", upx=False)

# PyInstaller recipe for FolderBuddy.app, used by mac/build.sh
import os
import re
from pathlib import Path

ROOT = Path(SPECPATH).parent
VERSION = re.search(r'__version__ = "(.+?)"', (ROOT / "app.py").read_text("utf-8"))[1]

a = Analysis(
    [str(ROOT / "app.py")],
    pathex=[str(ROOT)],
    datas=[(str(ROOT / "pictures"), "pictures"),
           (str(ROOT / "exiftool"), "exiftool")],
    hiddenimports=["devices_mac", "ImageCaptureCore", "Foundation", "AppKit"],
    excludes=["tkinter", "tqdm", "numpy", "PIL", "PySide6.QtNetwork",
              "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtOpenGL"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, exclude_binaries=True, name="FolderBuddy", console=False,
    # "universal2" makes one app for Intel and Apple chips. That needs a Python
    # with both inside (python.org has it, Homebrew doesn't).
    target_arch=os.environ.get("FOLDERBUDDY_ARCH"),
)
folder = COLLECT(exe, a.binaries, a.datas, name="FolderBuddy")
app = BUNDLE(
    folder,
    name="FolderBuddy.app",
    icon=str(ROOT / "pictures" / "icon.icns"),
    bundle_identifier="io.github.invictu520.folderbuddy",
    version=VERSION,
    info_plist={
        "CFBundleDisplayName": "FolderBuddy",
        "CFBundleDevelopmentRegion": "de",
        # Makes Apple's own dialogs (choose a folder, …) appear in German.
        "CFBundleLocalizations": ["de"],
        "LSMinimumSystemVersion": "14.0",
        "LSApplicationCategoryType": "public.app-category.photography",
        "NSHighResolutionCapable": True,
        "NSRequiresAquaSystemAppearance": True,
        # Shown when macOS asks whether FolderBuddy may do something.
        "NSCameraUsageDescription":
            "So kann FolderBuddy die Fotos von deinem iPhone übertragen.",
        "NSDownloadsFolderUsageDescription":
            "Hier sucht FolderBuddy nach Fotos, die du heruntergeladen hast.",
        "NSDesktopFolderUsageDescription":
            "FolderBuddy überträgt die Fotos aus dem Ordner, den du auswählst.",
        "NSDocumentsFolderUsageDescription":
            "FolderBuddy überträgt die Fotos aus dem Ordner, den du auswählst.",
        "NSRemovableVolumesUsageDescription":
            "FolderBuddy liest Fotos von dieser Festplatte oder sammelt sie dort.",
        "NSNetworkVolumesUsageDescription":
            "FolderBuddy liest Fotos von diesem Laufwerk oder sammelt sie dort.",
    },
)

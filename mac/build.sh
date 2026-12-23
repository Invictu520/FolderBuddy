#!/bin/sh
# Builds dist/FolderBuddy.app and dist/FolderBuddy.dmg. Needs a Mac with
# Python 3.12 or newer; GitHub does the same in .github/workflows/mac-app.yml.
set -eu
cd "$(dirname "$0")/.."

python3 -m pip install --quiet -r mac/requirements.txt
sh mac/get_exiftool.sh
rm -rf build dist
python3 -m PyInstaller --noconfirm --log-level WARN mac/FolderBuddy.spec
codesign --verify --deep --strict dist/FolderBuddy.app

# Disk image with the app and a shortcut to the Applications folder
content=$(mktemp -d)
cp -R dist/FolderBuddy.app "$content/"
ln -s /Applications "$content/Applications"
for attempt in 1 2 3; do  # hdiutil is sometimes "busy" on build machines
    hdiutil create -quiet -ov -volname FolderBuddy -srcfolder "$content" \
        -format UDZO dist/FolderBuddy.dmg && break
    sleep 5
done
rm -rf "$content"
ls -lh dist/FolderBuddy.dmg

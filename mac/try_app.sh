#!/bin/sh
# Tries out the finished app the way it will be used: from the disk image, with
# nothing but a bare macOS around it. Screenshots go to the folder "screenshots".
set -eu
cd "$(dirname "$0")/.."
mkdir -p screenshots
work=$(mktemp -d)
volume="$work/volume"
mkdir "$volume"
hdiutil attach -quiet -nobrowse -readonly -mountpoint "$volume" dist/FolderBuddy.dmg
cp -R "$volume/FolderBuddy.app" "$work/"
hdiutil detach -quiet "$volume"
app="$work/FolderBuddy.app"
exe="$app/Contents/MacOS/FolderBuddy"
bare() { env -i HOME="$HOME" PATH=/usr/bin:/bin:/usr/sbin:/sbin "$@"; }

echo "== Signature and chips"
codesign --verify --deep --strict "$app"
lipo -archs "$exe"

echo "== Is everything inside?"
bare "$exe" --check

echo "== Sorting real photos"
mkdir "$work/in"
exiftool() { /usr/bin/perl exiftool/exiftool -q -overwrite_original "$@"; }
cp pictures/leaf.jpg "$work/photo.jpg"
exiftool -DateTimeOriginal="2026:03:08 10:00:00" "$work/photo.jpg"
if sips -s format heic "$work/photo.jpg" --out "$work/in/IMG_1.HEIC" > /dev/null 2>&1 \
        && test -s "$work/in/IMG_1.HEIC"; then
    exiftool -DateTimeOriginal="2026:03:08 10:00:00" "$work/in/IMG_1.HEIC"
else
    echo "(This machine can't write HEIC, a JPEG stands in.)"
    cp "$work/photo.jpg" "$work/in/IMG_1.HEIC"
fi
cp pictures/start_mac.jpg "$work/in/IMG_2.JPG"
exiftool -DateTimeOriginal="2025:12:24 18:00:00" "$work/in/IMG_2.JPG"
cp pictures/movie.jpg "$work/in/IMG-20250704-WA0001.jpg"   # no capture date
bare "$exe" --cli --source "$work/in" --dest "$work/out" --copy \
    --month-style german --year-suffix "" --quiet
(cd "$work/out" && find . -type f ! -name ".*" | sort) | tee "$work/found"
printf '%s\n' "./2025/07_Juli/IMG-20250704-WA0001.jpg" \
    "./2025/12_Dezember/IMG_2.JPG" "./2026/03_März/IMG_1.HEIC" > "$work/expected"
diff "$work/expected" "$work/found"

echo "== The window, with a simulated iPhone"
open -n --env FOLDERBUDDY_FAKE_IPHONE="$work/in" "$app"
for second in $(seq 1 60); do  # the very first start takes a while
    pgrep -f "$exe --iphone-helper" > /dev/null && break
    sleep 1
done
echo "up after $second s"
sleep 5
screencapture -x "screenshots/20 Die fertige App.png" || true
pgrep -fl "$exe" || { echo "The app isn't running."; exit 1; }
test "$(pgrep -f "$exe --iphone-helper" | wc -l)" -eq 1
pkill -TERM -f "$exe\$"
sleep 3
if pgrep -fl "$exe"; then echo "Something is still running."; exit 1; fi
tail -5 "$HOME/Library/Logs/FolderBuddy/folderbuddy.log"
echo "== All good"

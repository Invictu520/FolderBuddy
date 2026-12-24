#!/bin/bash
# Tries out FolderBuddy on a Windows 11 for real people, in a virtual machine on
# Linux. The machine lends it what GitHub's own Windows doesn't have: a phone on the
# cable (QEMU's usb-mtp, which speaks the same language as Android), a memory card
# and an external drive. They can be pulled in the middle of a transfer.
#
#   windows/try_phone.sh        expects dist/FolderBuddy-Setup.exe
#
# Needs Linux with KVM, Docker and about 60 GB of disk space. The work inside
# Windows is done by test_phone.py; this script plays the hand on the cable.
set -euo pipefail
cd "$(dirname "$0")/.."
work=${WORK:-$PWD/build/phone}
monitor=7100
rm -rf "$work"
mkdir -p "$work"/{oem,shared,storage,phone,images}

echo "== What Windows will need"
python3 -m pip download --quiet --only-binary=:all: --platform win_amd64 \
    --python-version 3.13 -d "$work/oem/wheels" -r windows/requirements.txt
curl -fsSL -o "$work/oem/python.exe" \
    https://www.python.org/ftp/python/3.13.9/python-3.13.9-amd64.exe
cp dist/FolderBuddy-Setup.exe windows/install.bat "$work/oem/"
mkdir "$work/oem/folderbuddy"
cp -r ./*.py pictures exiftool windows/test_phone.py "$work/oem/folderbuddy/"

echo "== The phone"
python3 windows/make_phone.py "$work/phone" "$work/shared/phone.json"
truncate -s 8G "$work/images/card.img" "$work/images/disk.img"

echo "== Windows"
docker run -d --name windows --device=/dev/kvm --device=/dev/net/tun \
    --cap-add NET_ADMIN --stop-timeout 30 -p 127.0.0.1:$monitor:$monitor \
    -e VERSION="${WINDOWS:-11}" -e LANGUAGE="${WINDOWS_LANGUAGE:-German}" \
    -e RAM_SIZE=8G -e CPU_CORES=4 -e DISK_SIZE=48G \
    -e MONITOR="telnet:0.0.0.0:$monitor,server,nowait,nodelay" \
    -v "$work/storage:/storage" -v "$work/shared:/shared" -v "$work/oem:/oem" \
    -v "$work/phone:/phone" -v "$work/images:/images" \
    docker.io/dockurr/windows > /dev/null
exec python3 windows/hand.py "$work/shared" $monitor "${MINUTES:-70}"

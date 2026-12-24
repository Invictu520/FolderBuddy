#!/bin/bash
# Tries out FolderBuddy on a Windows 11 for real people, in a virtual machine on
# Linux. The machine lends it what GitHub's own Windows doesn't have: a phone on the
# cable (QEMU's usb-mtp, which speaks the same language as Android), a memory card
# and an external drive. They can be pulled in the middle of a transfer.
#
#   windows/virtual/try_phone.sh        expects dist/FolderBuddy-Setup.exe
#   windows/virtual/try_phone.sh install, windows/virtual/try_phone.sh test
#                                       the same in two steps
#
# Needs Linux with KVM, Docker and about 45 GB of disk space, by default in
# build/phone. The Windows is the one that Microsoft offers for trying things out.
# The work inside is done by test_phone.py; hand.py is the hand on the cable.
set -euo pipefail
cd "$(dirname "$0")/../.."
here=windows/virtual
work=${WORK:-$PWD/build/phone}
if [ "${1:-}" = test ]; then exec python3 $here/hand.py "$work" test; fi
rm -rf "${work:?}"/*
mkdir -p "$work"/{oem,shared,storage,phone,images}

echo "== What Windows will need"
python3 -m pip install --quiet pillow "$(grep PySide6 windows/requirements.txt)"
python3 -m pip download --quiet --only-binary=:all: --platform win_amd64 \
    --python-version 3.13 -d "$work/oem/wheels" "$(grep PySide6 windows/requirements.txt)"
curl -fsSL -o "$work/oem/python.exe" \
    https://www.python.org/ftp/python/3.13.9/python-3.13.9-amd64.exe
cp dist/FolderBuddy-Setup.exe $here/install.bat "$work/oem/"
mkdir -p "$work/oem/folderbuddy/exiftool"
cp -r ./*.py pictures $here/test_phone.py "$work/oem/folderbuddy/"
version=$(sed -n 's/^\$version = "\(.*\)"/\1/p' windows/get_exiftool.ps1)
curl -fsSL "https://registry.npmjs.org/exiftool-vendored.exe/-/exiftool-vendored.exe-$version.tgz" |
    tar -xz -C "$work/oem/folderbuddy/exiftool" --strip-components=2 package/bin

echo "== The phone"
QT_QPA_PLATFORM=offscreen python3 $here/make_phone.py "$work/phone" "$work/shared/phone.json"

echo "== The memory card and the drive"
sudo apt-get install -y -qq exfatprogs > /dev/null
for disk in "card KARTE" "disk Backup"; do
    read -r name label <<< "$disk"
    truncate -s 8G "$work/images/$name.img"
    echo 'type=7' | sfdisk -q "$work/images/$name.img"
    # The partition begins after 2048 sectors.
    loop=$(sudo losetup --offset 1048576 --find --show "$work/images/$name.img")
    sudo mkfs.exfat -L "$label" "$loop" > /dev/null
    sudo losetup -d "$loop"
done

# Where hand.py can be reached from the virtual machine
gateway=$(docker network inspect bridge -f '{{(index .IPAM.Config 0).Gateway}}')
echo "$gateway 7300" > "$work/shared/hand.txt"

echo "== Windows"
# "cables" is the USB controller that everything gets plugged into.
docker run -d --name windows --device=/dev/kvm --device=/dev/net/tun \
    --cap-add NET_ADMIN --stop-timeout 30 \
    -e VERSION="${WINDOWS:-11e}" -e LANGUAGE="${WINDOWS_LANGUAGE:-German}" \
    -e RAM_SIZE=8G -e CPU_CORES=4 -e DISK_SIZE=64G \
    -e ARGUMENTS="-monitor unix:/images/monitor.sock,server,nowait -device qemu-xhci,id=cables" \
    -v "$work/storage:/storage" -v "$work/shared:/shared" -v "$work/oem:/oem" \
    -v "$work/phone:/phone" -v "$work/images:/images" \
    docker.io/dockurr/windows > /dev/null
python3 $here/hand.py "$work" install
if [ "${1:-}" != install ]; then python3 $here/hand.py "$work" test; fi

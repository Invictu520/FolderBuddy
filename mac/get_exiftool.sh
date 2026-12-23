#!/bin/sh
# Downloads exiftool (Perl version) into the folder "exiftool" next to main.py.
# The npm registry keeps every version; exiftool.org only offers the latest.
set -eu
VERSION=13.69.0
SHA256=08ec5f47d41a37662f31e084608e1ba3888c907eb5883ee350b393b67d3e7c6b

cd "$(dirname "$0")/.."
archive=$(mktemp)
curl -fsSL --retry 3 -o "$archive" \
    "https://registry.npmjs.org/exiftool-vendored.pl/-/exiftool-vendored.pl-$VERSION.tgz"
echo "$SHA256  $archive" | shasum -a 256 -c -
rm -rf exiftool
mkdir exiftool
tar -xzf "$archive" -C exiftool --strip-components=2 \
    package/bin/exiftool package/bin/lib package/bin/README
rm "$archive"
perl exiftool/exiftool -ver

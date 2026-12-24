"""Fills a folder with what is on an Android phone, for try_phone.sh.

    python3 windows/virtual/make_phone.py FOLDER LIST.json

The list has the SHA-1 of every file. All names are plain ASCII, because QEMU can't
pass on others. The dates of the files don't get through either.
"""

import hashlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from test_app import jpeg, make, movie  # noqa: E402

phone, listing = Path(sys.argv[1]), Path(sys.argv[2])
start = datetime(2026, 12, 1, 9, 30)
pictures = [p.read_bytes()[2:] for p in sorted((ROOT / "pictures").glob("*.jpg"))]


def photo(when: datetime, i: int) -> bytes:
    """One of our pictures with a capture date, and no two alike."""
    return jpeg(when.strftime("%Y:%m:%d %H:%M:%S"))[:-2] + pictures[i % len(pictures)] + \
        i.to_bytes(4, "big")


for i in range(60):
    when = start + timedelta(hours=7 * i)
    make(phone / "DCIM" / "Camera" / f"PXL_{when:%Y%m%d_%H%M%S}000.jpg", photo(when, i), when)
make(phone / "DCIM" / "Camera" / "VID_20261224_180000.mp4",
     movie(datetime(2026, 12, 24, 17, tzinfo=timezone.utc)) + os.urandom(30_000_000),
     datetime(2026, 12, 24, 18, 0, 30))
make(phone / "DCIM" / "Camera" / ".trashed-1700000000-IMG.jpg", b"thrown away", start)
make(phone / "DCIM" / "Camera" / "Burst" / "00001.jpg", photo(start, 71), start)
make(phone / "DCIM" / ".thumbnails" / "1.jpg", b"tiny", start)
for i in range(3):
    make(phone / "Pictures" / "Screenshots" / f"Screenshot_2026110{i + 1}.png",
         b"\x89PNG no date " + bytes([i]), start)
media = phone / "Android" / "media" / "com.whatsapp" / "WhatsApp" / "Media"
make(media / "WhatsApp Images" / "IMG-20261005-WA0001.jpg", b"no date inside", start)
make(media / "WhatsApp Images" / "Sent" / "IMG-20261006-WA0001.jpg", b"my own", start)
make(media / "WhatsApp Video" / "VID-20261007-WA0001.mp4", b"no date either", start)
make(phone / "Download" / "Rechnung.pdf", b"%PDF", start)
make(phone / "Music" / "Cover.jpg", b"cover", start)
for i in range(40):     # these take a while, for pulling the cable
    when = datetime(2026, 9, 1, 12) + timedelta(hours=9 * i)
    make(phone / "Pictures" / "Gross" / f"IMG_{i:03}.jpg",
         jpeg(when.strftime("%Y:%m:%d %H:%M:%S"), os.urandom(12_000_000 + i)), when)

for i in range(3000):   # and these show how much time there is lost on the way
    when = datetime(2026, 1, 1, 12) + timedelta(hours=2 * i)
    make(phone / "Pictures" / "Viele" / f"IMG_{i:04}.jpg",
         jpeg(when.strftime("%Y:%m:%d %H:%M:%S"), os.urandom(2000 + i)), when)

listing.write_text(json.dumps({
    p.relative_to(phone).as_posix(): hashlib.sha1(p.read_bytes()).hexdigest()
    for p in phone.rglob("*") if p.is_file()}, ensure_ascii=False), "utf-8")
print(sum(p.is_file() for p in phone.rglob("*")), "files on the phone")

"""
Tests for the simple app: photo sources, the iPhone helper and the window.

The iPhone tests use the simulated phone from devices.py. On a Mac, the code for
Apple's ImageCaptureCore is tested as well, with a stand-in for the phone. What
only the app for Windows has is in test_windows.py.
"""

import faulthandler
import json
import os
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import devices  # noqa: E402
import main as fb  # noqa: E402
import sources  # noqa: E402


def make(path: Path, content: bytes, when: datetime | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    if when is not None:
        os.utime(path, (when.timestamp(), when.timestamp()))
    return path


def move(folder: Path, to: Path) -> Path:
    """Rename a folder. Windows refuses that while the app is looking into it."""
    end = time.monotonic() + 10
    while True:
        try:
            return folder.rename(to)
        except PermissionError:
            if time.monotonic() > end:
                raise
            time.sleep(.01)


def tiff(date: str) -> bytes:
    """The smallest EXIF block that carries DateTimeOriginal."""
    text = date.encode("ascii") + b"\0"
    return (b"II*\0" + struct.pack("<I", 8)
            + struct.pack("<HHHIII", 1, 0x8769, 4, 1, 26, 0)
            + struct.pack("<HHHIII", 1, 0x9003, 2, len(text), 44, 0) + text)


def jpeg(date: str, extra: bytes = b"") -> bytes:
    exif = b"Exif\0\0" + tiff(date)
    return (b"\xff\xd8\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif
            + b"\xff\xd9" + extra)


def movie(when: datetime) -> bytes:
    def atom(kind, body):
        return struct.pack(">I4s", 8 + len(body), kind) + body
    seconds = int((when - datetime(1904, 1, 1, tzinfo=timezone.utc)).total_seconds())
    mvhd = struct.pack(">IIIII", 0, seconds, seconds, 600, 600) + b"\0" * 80
    return (atom(b"ftyp", b"qt  \0\0\0\0qt  ") + atom(b"mdat", b"\0" * 500)
            + atom(b"moov", atom(b"mvhd", mvhd)))


class TempDirs(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        self.dest = self.root / "Fotos"

    def importer(self) -> fb.Importer:
        importer = fb.Importer(self.dest, month_style="german", copy=True)
        importer.open()
        self.addCleanup(importer.close)
        return importer

    def tree(self) -> dict[str, bytes]:
        return {p.relative_to(self.dest).as_posix(): p.read_bytes()
                for p in fb.walk_files(self.dest)}


class TestDates(TempDirs):
    def test_dates_without_exiftool(self):
        jpg = make(self.root / "a.jpg", jpeg("2024:07:14 18:22:05"))
        self.assertEqual(fb.simple_date(jpg), datetime(2024, 7, 14, 18, 22, 5))
        # HEIC lists the word "Exif" in its directory before the real block.
        heic = make(self.root / "a.heic", b"\0\0\0\x18ftypheic" + b"infeExif\0\0\0\x15"
                    + b"\0" * 900 + b"\0\0\0\x06Exif\0\0" + tiff("2023:01:02 03:04:05"))
        self.assertEqual(fb.simple_date(heic), datetime(2023, 1, 2, 3, 4, 5))
        when = datetime(2026, 3, 31, 22, 30, tzinfo=timezone.utc)
        mov = make(self.root / "a.mov", movie(when))
        self.assertEqual(fb.simple_date(mov),
                         when.astimezone().replace(tzinfo=None))
        for junk in (b"", b"Exif\0\0II*\0", b"\0\0\0\0moov", b"\xff" * 50):
            for name in ("x.jpg", "x.mov", "x.png", "x.dng"):
                self.assertIsNone(fb.simple_date(make(self.root / name, junk)))

    def test_date_in_file_name(self):
        for name, date in {
            "IMG-20230415-WA0001.jpg": (2023, 4, 15),
            "20230415_123456.mp4": (2023, 4, 15),
            "20230415123456.jpg": (2023, 4, 15),
            "2023-04-15 12.34.56.jpg": (2023, 4, 15),
            "Bildschirmfoto 2023-04-15 um 12.34.56.png": (2023, 4, 15),
        }.items():
            self.assertEqual(fb.date_from_name(name), datetime(*date), name)
        for name in ("IMG_1234.HEIC", "DSC01592.JPG", "20230231.jpg",
                     "2023-0415.jpg", "120230415.jpg", "20230415123.jpg",
                     f"{datetime.now().year + 2}0101.jpg"):
            self.assertIsNone(fb.date_from_name(name), name)

    def test_app_works_when_macos_has_no_perl(self):
        src = make(self.root / "in" / "a.jpg", jpeg("2024:07:14 18:22:05"))
        with patch.object(fb, "exiftool_command", lambda: ["/does/not/exist"]):
            with self.assertRaises(fb.ExiftoolMissing):
                fb.read_dates_batch([src])
            with patch.object(fb, "DATES_WITHOUT_EXIFTOOL", True):
                self.assertEqual(fb.read_dates_batch([src])[src][0],
                                 datetime(2024, 7, 14, 18, 22, 5))

    @patch.object(fb, "DATES_WITHOUT_EXIFTOOL", True)
    def test_app_works_when_exiftool_does_not(self):
        src = make(self.root / "in" / "a.jpg", jpeg("2024:07:14 18:22:05"))
        when = datetime(2024, 7, 14, 18, 22, 5)
        for command in ([str(self.root)],                          # not a program
                        [sys.executable, "-c", "raise SystemExit(1)"],
                        [sys.executable, "-c", "print('no JSON')"]):
            with patch.object(fb, "exiftool_command", lambda c=command: c):
                self.assertEqual(fb.read_dates_batch([src])[src][0], when, command)
        # A damaged file that it never finishes with.
        never = [sys.executable, "-c", "import time; time.sleep(60)"]
        real_run = subprocess.run

        def impatient(*args, **kwargs):
            self.assertGreater(kwargs["timeout"], 30)
            return real_run(*args, **{**kwargs, "timeout": .3})
        with patch.object(fb, "exiftool_command", lambda: never), \
                patch.object(fb.subprocess, "run", impatient):
            self.assertEqual(fb.read_dates_batch([src])[src][0], when)

    def test_settings_survive_any_folder_name(self):
        ini = self.root / "folderbuddy.ini"
        for name in ("100 % Urlaub", "%(home)s", "Fotos [alt] = neu; #1", "Ängström"):
            fb.save_settings({"dest": f"/Users/mama/{name}"}, ini)
            self.assertEqual(fb.load_settings(ini)["dest"], f"/Users/mama/{name}")

    def test_photos_matter_more_than_log_and_cache(self):
        src = make(self.root / "in" / "a.jpg", jpeg("2024:07:14 18:22:05"))
        in_the_way = make(self.root / "file", b"x")
        with patch.object(fb, "DATES_WITHOUT_EXIFTOOL", True), \
                patch.object(fb.HashCache, "save", side_effect=PermissionError):
            importer = fb.Importer(self.dest, month_style="german",
                                   log_file=in_the_way / "log.csv")
            importer.open()
            importer.add([src])
            importer.close()
        self.assertEqual(list(self.tree()), ["2024/07_Juli/a.jpg"])


@patch.object(fb, "DATES_WITHOUT_EXIFTOOL", True)
class TestSources(TempDirs):
    def run_all(self, source, importer=None, **kwargs):
        importer = importer or self.importer()
        check = sources.check(source, importer)
        return check, sources.transfer(source, check.new, importer, **kwargs)

    def test_folder(self):
        src = self.root / "iCloud-Fotos"
        make(src / "IMG_1.JPG", jpeg("2026:12:20 10:00:00"))
        make(src / "sub" / "IMG_2.jpg", jpeg("2026:11:02 10:00:00"))
        make(src / "sub" / "._IMG_2.jpg", b"macOS junk")
        make(src / "IMG_1.AAE", b"edit instructions")
        make(src / "clip.mov", movie(datetime(2026, 11, 5, tzinfo=timezone.utc)))
        source = sources.FolderSource.from_folder(src)
        check, result = self.run_all(source)
        self.assertEqual((check.photos, check.videos, check.known), (2, 1, 0))
        self.assertEqual((result.photos, result.videos, result.failed), (2, 1, []))
        self.assertEqual(sorted(self.tree()), [
            "2026/11_November/IMG_2.jpg", "2026/11_November/clip.mov",
            "2026/12_Dezember/IMG_1.JPG"])
        self.assertTrue((src / "IMG_1.JPG").exists())  # originals stay
        # The second time there is nothing left to do.
        again = sources.check(source, self.importer())
        self.assertEqual((again.new, again.known), ([], 3))

    def test_padded_camera_files_are_not_mistaken_for_each_other(self):
        """Same name, same size, different photo: both must arrive."""
        when = datetime(2026, 5, 25, 11, 0)
        for i, folder in enumerate(("100MSDCF", "101MSDCF")):
            make(self.root / "in" / folder / "DSC00001.JPG",
                 jpeg("2026:05:25 11:00:00", bytes([i]) * 500),
                 when + timedelta(days=i))
        check, result = self.run_all(
            sources.FolderSource.from_folder(self.root / "in" / "100MSDCF"))
        self.assertEqual(result.photos, 1)
        check, result = self.run_all(
            sources.FolderSource.from_folder(self.root / "in" / "101MSDCF"))
        self.assertEqual((check.photos, result.photos), (1, 1))
        self.assertEqual(len(self.tree()), 2)

    def test_renamed_copy_is_recognised_by_content(self):
        photo = jpeg("2026:12:20 10:00:00")
        make(self.root / "in" / "IMG_1.JPG", photo)
        make(self.root / "in" / "IMG_1 (1).JPG", photo)
        check, result = self.run_all(
            sources.FolderSource.from_folder(self.root / "in"))
        self.assertEqual((check.photos, result.photos), (1, 1))
        make(self.root / "more" / "Kopie.JPG", photo)
        check = sources.check(
            sources.FolderSource.from_folder(self.root / "more"), self.importer())
        self.assertEqual((check.new, check.known), ([], 1))

    def make_zip(self, date=(2026, 12, 21, 9, 30, 0)) -> Path:
        path = self.root / "iCloud-Fotos.zip"
        with zipfile.ZipFile(path, "w") as archive:
            def put(name, content):
                archive.writestr(zipfile.ZipInfo(name, date), content)
            put("iCloud-Fotos/IMG_1.HEIC",
                b"\0\0\0\x18ftypheicExif\0\0" + tiff("2026:12:20 10:00:00"))
            put("iCloud-Fotos/ohne Datum.png", b"no date inside")
            put("Album/IMG_1.HEIC",
                b"\0\0\0\x18ftypheicExif\0\0" + tiff("2026:12:20 10:00:00"))
            put("__MACOSX/iCloud-Fotos/._IMG_1.HEIC", b"junk")
            put("../../evil.jpg", b"must not escape")
            put("iCloud-Fotos/info.json", b"{}")
        return path

    def test_zip(self):
        source = sources.ZipSource(self.make_zip())
        check, result = self.run_all(source)
        self.assertEqual((check.photos, result.photos), (3, 3))
        self.assertEqual(sorted(self.tree()), [
            "2026/12_Dezember/IMG_1.HEIC", "2026/12_Dezember/evil.jpg",
            "2026/12_Dezember/ohne Datum.png"])
        self.assertFalse(list(self.root.rglob("evil.jpg"))[1:])
        again = sources.check(source, self.importer())
        self.assertEqual((again.new, again.known), ([], 3))

    def test_zip_without_dates_is_recognised_by_checksum(self):
        source = sources.ZipSource(self.make_zip(date=(1980, 1, 1, 0, 0, 0)))
        self.run_all(source)
        self.assertEqual(sources.check(source, self.importer()).new, [])

    def test_photos_on_a_full_drive_are_only_read_when_needed(self):
        for i in range(40):
            make(self.dest / "Alte Fotos" / f"alt {i}.jpg", b"old" * (100 + i))
        same = make(self.dest / "Alte Fotos" / "Oma.jpg", jpeg("2020:01:01 10:00:00"))
        make(self.root / "in" / "IMG_7.JPG", same.read_bytes())     # other name
        make(self.root / "in" / "IMG_8.JPG", jpeg("2020:01:02 10:00:00", b"new"))
        read = []
        real = fb.compute_hash
        with patch.object(fb, "compute_hash", lambda p: read.append(Path(p)) or real(p)):
            for _ in range(2):
                importer = fb.Importer(self.dest, month_style="german", copy=True,
                                       lazy=True)
                importer.open()
                source = sources.FolderSource.from_folder(self.root / "in")
                check = sources.check(source, importer)
                self.assertEqual(check.known + check.total, 2)
                self.assertEqual([i.name for i in check.new], ["IMG_8.JPG"][:check.total])
                sources.transfer(source, check.new, importer)
                importer.close()
        self.assertEqual(check.total, 0)
        self.assertEqual({p.name for p in read if self.dest in p.parents}, {"Oma.jpg"})
        # Version 1 of the script takes everything in this file for granted.
        cache = json.loads((self.dest / fb.DEFAULT_CACHE_NAME).read_text())
        self.assertTrue(cache and all(entry["sha1"] for entry in cache.values()))

    def test_drive_that_stores_less_than_a_mac(self):
        """exFAT and FAT32: no permissions, coarse times, umlauts in two parts."""
        src = make(self.root / "in" / "Übung.jpg", jpeg("2024:07:14 18:22:05"),
                   datetime(2024, 7, 14, 18, 22, 5, 678000))
        with patch.object(fb.shutil, "copystat", side_effect=OSError(22, "Invalid")):
            source = sources.FolderSource.from_folder(self.root / "in")
            result = sources.transfer(source, source.items(), self.importer())
        self.assertEqual((result.total, result.failed), (1, []))
        copied = next(fb.walk_files(self.dest))
        self.assertAlmostEqual(copied.stat().st_mtime, src.stat().st_mtime, delta=.01)
        os.utime(copied, (0, int(src.stat().st_mtime) // 2 * 2))
        copied.rename(copied.with_name(unicodedata.normalize("NFD", copied.name)))
        importer = fb.Importer(self.dest, lazy=True)
        importer.open()
        with patch.object(fb, "compute_hash", side_effect=AssertionError):
            self.assertEqual(sources.check(source, importer).new, [])

    def test_broken_zip(self):
        path = make(self.root / "kaputt.zip", b"PK\x03\x04 but not really")
        with self.assertRaises(sources.BadSource):
            sources.ZipSource(path).items()

    def test_cancel_keeps_what_has_arrived(self):
        for i in range(5):
            make(self.root / "in" / f"IMG_{i}.jpg", jpeg("2026:12:20 10:00:00", bytes(i)))
        steps = []
        _, result = self.run_all(
            sources.FolderSource.from_folder(self.root / "in"),
            on_progress=lambda p: steps.append(p.files),
            cancelled=lambda: bool(steps) and steps[-1] >= 2)
        self.assertEqual((result.ended, result.photos), ("cancelled", 2))
        self.assertEqual(len(self.tree()), 2)
        self.assertFalse(list(self.dest.rglob("*.partial")))

    def test_lost_destination_stops_everything_at_once(self):
        """Not after reading the whole phone, and without a new folder."""
        files = [make(self.root / "in" / f"{i}.jpg", jpeg("2024:07:14 18:22:05",
                      bytes([i]) * i)) for i in range(1, 40)]
        with zipfile.ZipFile(self.root / "a.zip", "w") as z:
            for path in files:
                z.write(path, path.name)
        for source in (sources.FolderSource.from_folder(self.root / "in"),
                       sources.ZipSource(self.root / "a.zip")):
            shutil.rmtree(self.dest, ignore_errors=True)
            seen = []

            def pull(progress, seen=seen):
                if progress.files > 13 and self.dest.exists():
                    seen.append(progress.files)
                    move(self.dest, self.root / f"pulled {source.title}")
            importer = self.importer()
            with self.assertRaises(sources.DestinationGone):
                sources.transfer(source, source.items(), importer,
                                 lambda p: (pull(p), seen.append(p.files)))
            importer.close()
            self.assertFalse(self.dest.exists())
            self.assertLess(max(seen), 28)

    def test_photo_gets_its_name_when_it_is_written(self):
        src = make(self.root / "a.jpg", b"x" * 3_000_000)
        target = self.dest / "a.jpg"

        def pull_the_cable(f):
            f.flush()
            self.assertEqual(os.fstat(f.fileno()).st_size, 3_000_000)
            self.assertFalse(target.exists())
            raise OSError(6, "Device not configured")
        with patch.object(fb, "_wait_until_written", pull_the_cable), \
                self.assertRaises(OSError):
            fb.safe_transfer(src, target, copy=False, careful=True)
        self.assertTrue(src.exists())
        self.assertFalse(target.exists())
        # Written, but the drive is gone before it has listed the file.
        with patch.object(fb, "_wait_until_listed", side_effect=OSError(6, "gone")), \
                self.assertRaises(OSError):
            fb.safe_transfer(src, target, copy=False, careful=True)
        self.assertTrue(src.exists())
        target.unlink()
        fb.safe_transfer(src, target, copy=False, careful=True)     # for real
        self.assertEqual(target.stat().st_size, 3_000_000)
        self.assertFalse(src.exists())

    def test_disk_full_is_noticed_before_anything_is_copied(self):
        make(self.root / "in" / "a.jpg", b"x" * 100)
        source = sources.FolderSource.from_folder(self.root / "in")
        importer = self.importer()
        check = sources.check(source, importer)
        with patch.object(sources.shutil, "disk_usage",
                          lambda _p: shutil._ntuple_diskusage(10, 10, 0)):
            with self.assertRaises(sources.NotEnoughSpace):
                sources.transfer(source, check.new, importer)
        self.assertEqual(self.tree(), {})

    def test_find_downloads(self):
        downloads = self.root / "Downloads"
        make(downloads / "Rechnung.pdf", b"%PDF")
        make(downloads / "Ohne Fotos" / "text.txt", b"hi")
        make(downloads / "IMG_9.jpg", jpeg("2026:12:01 10:00:00"))
        make(downloads / "Urlaub" / "IMG_1.jpg", jpeg("2026:08:01 10:00:00"))
        make(downloads / "kaputt.zip", b"not a zip")
        shutil.move(self.make_zip(), downloads / "iCloud-Fotos.zip")
        found = sources.find_downloads(downloads, self.importer())
        self.assertEqual({d.title: d.check.total for d in found},
                         {"Einzelne Fotos": 1, "Urlaub": 1, "iCloud-Fotos": 3})

    def test_unfinished_downloads_are_no_photos(self):
        downloads = self.root / "Downloads"
        half = jpeg("2024:07:14 18:22:05")[:40]
        make(downloads / "firefox.HEIC", b"")                    # still empty
        make(downloads / "firefox.HEIC.part", half)
        make(downloads / "safari.JPG.download" / "safari.JPG", half)
        make(downloads / "chrome.crdownload", half)
        make(downloads / "Urlaub" / "b.JPG.download" / "b.JPG", half)
        with zipfile.ZipFile(downloads / "leer.zip", "w") as z:
            z.writestr("a.jpg", b"")
        self.assertEqual(sources.find_downloads(downloads, self.importer()), [])
        self.assertTrue(sources.download_running(downloads))
        # Aborted last week: nobody has to wait for that any more.
        for path in downloads.rglob("*"):
            os.utime(path, (time.time() - 7 * 86400,) * 2)
        self.assertFalse(sources.download_running(downloads))

    def test_folders_that_are_no_photo_folders(self):
        home = self.root / "home"
        make(home / "Library" / "Caches" / "icon.png", b"icon")
        make(home / "AppData" / "Local" / "icon.png", b"icon")
        system = ([home / "AppData", home / "AppData" / "Local",
                   Path(os.environ["SystemRoot"], "Web")] if os.name == "nt"
                  else [home / "Library"])
        make(home / "Pictures" / "a.jpg", jpeg("2024:07:14 18:22:05"))
        make(home / "Pictures" / "Spiel.app" / "logo.png", b"logo")
        make(home / "Pictures" / "Mediathek.photoslibrary" / "x.jpg", b"x")
        with patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home)}):
            for folder in (home, home.parent, Path(home.anchor), *system,
                           home / "Pictures" / "Spiel.app",
                           home / "Pictures" / "Mediathek.photoslibrary"):
                with self.assertRaises(sources.BadSource, msg=str(folder)):
                    sources.FolderSource.from_folder(folder)
            found = sources.FolderSource.from_folder(home / "Pictures")
            self.assertEqual([i.name for i in found.items()], ["a.jpg"])
            # A link to the home folder must not spoil the whole list.
            try:
                (home / "Pictures" / "Zuhause").symlink_to(home, True)
            except OSError:
                return  # Windows doesn't let everybody do that
            self.assertEqual([d.title for d in sources.find_downloads(
                home / "Pictures", self.importer())], ["Einzelne Fotos"])

    @unittest.skipIf(getattr(os, "geteuid", lambda: 0)() == 0, "root may do anything")
    def test_forbidden_folder_does_not_look_empty(self):
        folder = self.root / "zu"
        make(folder / "a.jpg", b"x")
        folder.chmod(0)
        self.addCleanup(folder.chmod, 0o700)
        with self.assertRaises(PermissionError):
            sources.FolderSource.from_folder(folder)

    def test_searching_a_big_folder_can_be_cancelled(self):
        make(self.root / "in" / "a.jpg", b"x")
        with self.assertRaises(fb.Cancelled):
            sources.FolderSource.from_folder(self.root / "in", cancelled=lambda: True)

    def test_live_photo_counts_as_one_photo(self):
        def item(name, taken=None):
            return sources.Item(name, 1, None, taken=taken)
        self.assertEqual(sources.count_media(
            [item("IMG_1.HEIC", 100.0), item("IMG_1.MOV", 101.0),
             item("IMG_2.MOV", 200.0), item("IMG_3.JPG"), item("IMG_3.mov")]), (2, 1))
        # Same number, but filmed on another day: a video of its own.
        self.assertEqual(sources.count_media(
            [item("IMG_1.HEIC", 100.0), item("IMG_1.MOV", 90_000.0)]), (1, 1))


@patch.object(fb, "DATES_WITHOUT_EXIFTOOL", True)
class TestIPhone(TempDirs):
    """The whole way from the phone to the folder, with a simulated phone."""

    def setUp(self):
        super().setUp()
        for patcher in (patch.object(devices, "WINDOWS", False),
                        patch.dict(os.environ, FOLDERBUDDY_LOOK="mac")):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.camera_roll = self.root / "DCIM"
        when = datetime(2026, 12, 20, 10, 0)
        for i in range(1, 6):
            make(self.camera_roll / "100APPLE" / f"IMG_{i}.HEIC",
                 b"\0\0\0\x18ftypheicExif\0\0" + tiff("2026:12:20 10:00:00")
                 + bytes([i]) * 100 * i, when + timedelta(minutes=i))
        make(self.camera_roll / "100APPLE" / "IMG_1.MOV",
             movie(when.astimezone()), when + timedelta(minutes=1, seconds=1))
        make(self.camera_roll / "100APPLE" / "IMG_2.AAE", b"edit instructions")
        make(self.camera_roll / "101APPLE" / "WhatsApp.jpg", b"no date inside",
             datetime(2026, 8, 3, 12, 0))

    def phone(self, plan="delay=0.02") -> devices.Device:
        env = {devices.FAKE_FOLDERS["phone"]: str(self.camera_roll),
               "FOLDERBUDDY_FAKE_PLAN": plan}
        states = []
        phone = devices.Device(lambda: states.append(phone.state))
        phone.states = states
        with patch.dict(os.environ, env):
            phone.start()
            self.wait_for(lambda: phone.state == devices.CONNECTED)
        self.addCleanup(phone.stop)
        return phone

    def wait_for(self, condition, seconds=10):
        end = time.monotonic() + seconds
        while not condition():
            self.assertLess(time.monotonic(), end, "timeout")
            time.sleep(0.01)

    def ready_phone(self, plan="delay=0.02"):
        phone = self.phone(plan)
        phone.open()
        self.wait_for(lambda: phone.state == devices.READY)
        return phone

    def test_states_until_ready(self):
        phone = self.ready_phone("delay=0.02,icloud=1")
        self.assertEqual(phone.states[:2], [devices.LOCKED, devices.CONNECTED])
        self.assertIn(devices.READING, phone.states)
        self.assertTrue(phone.icloud_photos)
        self.assertEqual(len(phone.files), 8)

    def test_transfer(self):
        source = sources.DeviceSource(self.ready_phone())
        importer = self.importer()
        check = sources.check(source, importer)
        self.assertEqual((check.photos, check.videos), (6, 0))  # one Live Photo
        steps = []
        result = sources.transfer(source, check.new, importer,
                                  lambda p: steps.append((p.files, p.bytes)))
        self.assertEqual((result.ended, result.photos, result.failed), ("done", 6, []))
        self.assertEqual(steps[-1], (7, sum(i.size for i in check.new)))
        self.assertEqual(steps, sorted(steps))  # the bar never jumps back
        self.assertEqual(sorted(self.tree()), [
            "2026/08_August/WhatsApp.jpg"] + [
            f"2026/12_Dezember/{n}" for n in (
                "IMG_1.HEIC", "IMG_1.MOV", "IMG_2.HEIC", "IMG_3.HEIC",
                "IMG_4.HEIC", "IMG_5.HEIC")])
        self.assertEqual(len(list(self.camera_roll.rglob("*.*"))), 8)
        self.assertEqual(sources.check(source, self.importer()).new, [])

    def test_unplugged_in_between(self):
        source = sources.DeviceSource(self.ready_phone("delay=0.02,unplug=3"))
        importer = self.importer()
        check = sources.check(source, importer)
        result = sources.transfer(source, check.new, importer)
        self.assertEqual(result.ended, "unplugged")
        self.assertEqual(len(self.tree()), 3)  # those are safe
        # Plugged in again: only the rest is left.
        source = sources.DeviceSource(self.ready_phone())
        check = sources.check(source, self.importer())
        self.assertEqual(len(check.new), 4)

    def test_one_bad_file_does_not_stop_the_rest(self):
        source = sources.DeviceSource(self.ready_phone("delay=0.02,fail=IMG_3"))
        importer = self.importer()
        with patch.object(sources.time, "sleep", lambda s: None):
            result = sources.transfer(source, source.items(), importer)
        self.assertEqual((result.ended, len(result.failed)), ("done", 1))
        self.assertIn("IMG_3.HEIC", result.failed[0])
        self.assertEqual(len(self.tree()), 6)

    def test_phone_that_stops_answering(self):
        """Three failures in a row are enough: no waiting for a thousand more."""
        source = sources.DeviceSource(self.ready_phone("delay=0.02,fail=IMG"))
        importer = self.importer()
        with patch.object(sources.time, "sleep", lambda s: None):
            result = sources.transfer(source, source.items(), importer)
        self.assertEqual((result.ended, len(result.failed)), ("stuck", 2))

    def test_ids_after_plugging_in_again(self):
        """The same id can mean another photo by then; name and size decide."""
        phone = self.ready_phone()
        old = next(f for f in phone.files if f.name == "IMG_2.HEIC")
        renumbered = devices.File(old.id + 100, old.name, old.size, old.when)
        (self.root / "a").mkdir()
        self.assertEqual([p.name for p in phone.save(renumbered, self.root / "a")],
                         ["IMG_2.HEIC"])
        with self.assertRaises(devices.SaveFailed):
            phone.save(devices.File(old.id, "IMG_99.HEIC", 5, None), self.root)

    def test_helper_ends_with_the_app(self):
        phone = self.phone()
        process = phone._process
        process.stdin.close()  # what happens when the app is gone
        self.assertEqual(process.wait(timeout=5), 0)


@unittest.skipUnless(sys.platform == "darwin", "ImageCaptureCore is part of macOS")
class TestImageCaptureCore(TempDirs):
    """Our half of the conversation with Apple's framework. No iPhone needed: a
    stand-in object plays the phone, and the real framework only has to start."""

    def connect(self):
        import devices_mac
        self.sent = []
        watcher = devices_mac.connect(lambda **message: self.sent.append(message))
        self.addCleanup(watcher.close)
        return watcher

    def types(self):
        return [m["type"] for m in self.sent if m["type"] != "log"]

    def wait_for(self, watcher, kind):
        end = time.monotonic() + 10
        while kind not in self.types():
            self.assertLess(time.monotonic(), end, f"no {kind!r} in {self.sent}")
            watcher.wait(0.05)
        return next(m for m in self.sent if m["type"] == kind)

    def test_framework_starts_without_a_phone(self):
        watcher = self.connect()
        start = time.monotonic()
        while time.monotonic() - start < 1:
            watcher.wait(0.05)
        self.assertTrue(watcher.browser.isBrowsing())
        self.assertEqual(self.types(), [])

    def test_messages_have_the_types_apple_sends(self):
        import devices_mac
        watcher = devices_mac.PhoneWatcher
        for method, arguments in (
                (watcher.deviceBrowser_didAddDevice_moreComing_, 3),
                (watcher.didDownloadFile_error_options_contextInfo_, 4)):
            self.assertTrue(method.signature.startswith(b"v@:@"), method.signature)
            self.assertEqual(method.selector.count(b":"), arguments)
        self.assertEqual(
            watcher.didReceiveDownloadProgressForFile_downloadedBytes_maxBytes_.signature,
            b"v@:@qq")

    def test_conversation_with_a_stand_in_phone(self):
        import ImageCaptureCore as ic
        from Foundation import NSDate, NSError, NSObject

        class StandInFile(NSObject):
            def name(self): return self.n
            def fileSize(self): return 10
            def creationDate(self): return NSDate.dateWithTimeIntervalSince1970_(1e9)

        class StandInPhone(NSObject):
            def name(self): return "Mein iPhone"
            def type(self): return ic.ICDeviceTypeCamera | ic.ICDeviceLocationTypeLocal
            def transportType(self): return ic.ICTransportTypeUSB
            def productKind(self): return "iPhone"
            def capabilities(self): return [ic.ICCameraDeviceSupportsHEIF]
            def mediaPresentation(self): return self.presentation
            def setMediaPresentation_(self, value): self.presentation = value
            def isAccessRestrictedAppleDevice(self): return self.locked
            def iCloudPhotosEnabled(self): return True
            def contentCatalogPercentCompleted(self): return 50
            def mediaFiles(self): return self.media
            def contents(self): return []
            def setDelegate_(self, delegate): self.delegate_ = delegate
            def cancelDownload(self): pass
            def requestCloseSession(self): pass

            def requestOpenSession(self):
                error = NSError.errorWithDomain_code_userInfo_(
                    "test", ic.ICReturnDeviceIsPasscodeLocked, None)
                self.delegate_.device_didOpenSessionWithError_(
                    self, error if self.locked else None)
                if not self.locked:
                    self.delegate_.deviceDidBecomeReadyWithCompleteContentCatalog_(self)

            def requestDownloadFile_options_downloadDelegate_didDownloadSelector_contextInfo_(
                    self, file, options, delegate, _selector, _context):
                if file.name() == "IMG_2.HEIC":
                    error = NSError.errorWithDomain_code_userInfo_(
                        "test", ic.ICReturnDownloadFailed, None)
                    delegate.didDownloadFile_error_options_contextInfo_(
                        file, error, {}, None)
                    return
                folder = options[ic.ICDownloadsDirectoryURL].path()
                Path(folder, file.name()).write_bytes(b"0123456789")
                delegate.didReceiveDownloadProgressForFile_downloadedBytes_maxBytes_(
                    file, 5, 10)
                delegate.didDownloadFile_error_options_contextInfo_(file, None, {}, None)

        phone = StandInPhone.alloc().init()
        phone.locked = True
        phone.presentation = ic.ICMediaPresentationConvertedAssets
        phone.media = []
        for i in (1, 2):
            file = StandInFile.alloc().init()
            file.n = f"IMG_{i}.HEIC"
            phone.media.append(file)

        watcher = self.connect()
        watcher.open()
        watcher.deviceBrowser_didAddDevice_moreComing_(watcher.browser, phone, False)
        self.assertTrue(self.wait_for(watcher, "device")["locked"])
        phone.locked = False
        watcher.cameraDeviceDidRemoveAccessRestriction_(phone)
        ready = self.wait_for(watcher, "ready")
        self.assertEqual(ready["files"], [(0, "IMG_1.HEIC", 10, 1e9),
                                          (1, "IMG_2.HEIC", 10, 1e9)])
        self.assertTrue(ready["icloud"])
        self.assertEqual(phone.presentation, ic.ICMediaPresentationOriginalAssets)

        self.root.joinpath("out").mkdir()
        watcher.save(0, str(self.root / "out"))
        watcher.save(1, str(self.root / "out"))
        self.assertEqual(self.wait_for(watcher, "bytes")["done"], 5)
        self.assertEqual(self.wait_for(watcher, "saved")["id"], 0)
        self.assertEqual(self.wait_for(watcher, "failed")["id"], 1)
        self.assertTrue((self.root / "out" / "IMG_1.HEIC").exists())

        # A photo is taken while the phone is still plugged in.
        self.sent.clear()
        file = StandInFile.alloc().init()
        file.n = "IMG_3.HEIC"
        phone.media.append(file)
        watcher.cameraDevice_didAddItems_(phone, [file])
        ready = self.wait_for(watcher, "ready")
        self.assertEqual([f[:2] for f in ready["files"]],
                         [(0, "IMG_1.HEIC"), (1, "IMG_2.HEIC"), (2, "IMG_3.HEIC")])
        watcher.didRemoveDevice_(phone)
        self.wait_for(watcher, "gone")


try:
    import PySide6  # noqa: F401
except ImportError:
    PySide6 = None


@unittest.skipUnless(PySide6, "needs PySide6")
class WindowTests(TempDirs):
    """Clicks through the app the way its users do.

    With FOLDERBUDDY_SCREENSHOTS=folder every screen is saved as a picture.
    """

    LOOK = "mac"        # or "windows"; both versions run on every system
    PATIENCE = 90       # seconds for one test

    @classmethod
    def setUpClass(cls):
        if sys.platform not in ("darwin", "win32"):
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        # A window that hangs says where, instead of blocking the build.
        faulthandler.dump_traceback_later(cls.PATIENCE, exit=True)
        import app
        cls.app = app
        cls.qt = app.QApplication.instance() or app.create_app()

    def setUp(self):
        super().setUp()
        faulthandler.dump_traceback_later(self.PATIENCE, exit=True)
        self.addCleanup(faulthandler.cancel_dump_traceback_later)
        self.home = self.root / "home"
        self.dest = self.home / "Pictures" / "Fotos"
        self.camera_roll = self.root / "DCIM"
        (self.home / "Downloads").mkdir(parents=True)
        self.opened = []
        env = {"HOME": str(self.home), "USERPROFILE": str(self.home),
               "APPDATA": str(self.home), "FOLDERBUDDY_LOOK": self.LOOK,
               devices.FAKE_FOLDERS["phone"]: str(self.camera_roll),
               devices.FAKE_FOLDERS["camera"]: str(self.root / "camera"),
               "FOLDERBUDDY_FAKE_CARD": str(self.root / "card")}
        for patcher in (patch.dict(os.environ, env),
                        patch.object(devices, "WINDOWS", self.LOOK == "windows"),
                        patch.object(fb, "DATES_WITHOUT_EXIFTOOL", True),
                        patch.object(fb, "open_folder", self.opened.append),
                        patch.object(self.app, "personal_folder",
                                     lambda name: self.home / name)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.app.save_settings(self.app.defaults())     # not the first start

    def pretend_drives(self) -> Path:
        """Folders in here count as external drives. Returns the first one."""
        volumes = self.root / "Volumes"

        def drive_of(path: Path) -> Path | None:
            inside = Path(path).is_relative_to(volumes) and Path(path) != volumes
            return volumes / Path(path).relative_to(volumes).parts[0] if inside else None
        for name, function in (("drive_of", drive_of), ("is_connected", Path.is_dir),
                               ("drive_name", lambda drive: drive.name)):
            patcher = patch.object(self.app, name, function)
            patcher.start()
            self.addCleanup(patcher.stop)
        (volumes / "Backup").mkdir(parents=True)
        return volumes / "Backup"

    def choose(self, folder: Path | None, change=None) -> str:
        """"Ändern", in the settings if nothing else is said. Returns the
        objection, if there is any."""
        with patch.object(self.app.QFileDialog, "getExistingDirectory",
                          lambda *_: str(folder or "")), \
                patch.object(self.app.QMessageBox, "warning") as warning:
            (change or self.window_.settings_screen._choose)()
        return warning.call_args.args[2] if warning.called else ""

    def photos(self, folder: Path, count: int, start: int = 1) -> None:
        from PySide6.QtGui import QColor, QImage
        for i in range(start, start + count):
            image = QImage(80, 60, QImage.Format.Format_RGB32)
            image.fill(QColor.fromHsv(i * 47 % 360, 150, 200))
            path = folder / f"IMG_{i}.JPG"
            path.parent.mkdir(parents=True, exist_ok=True)
            image.save(str(path))
            exif = b"Exif\0\0" + tiff(f"2026:{12 - i % 2}:{1 + i % 28:02d} 10:00:00")
            data = path.read_bytes()
            path.write_bytes(data[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2)
                             + exif + data[2:])

    def window(self, plan="delay=0.02"):
        os.environ["FOLDERBUDDY_FAKE_PLAN"] = plan
        window = self.app.Window()
        window.show()
        self.addCleanup(window.close)
        self.window_ = window
        return window

    def run_window(self, condition, seconds) -> None:
        """Let the window live, with the same event loop as in the real app,
        until the condition is met or the time is up."""
        from PySide6.QtCore import QEventLoop, QTimer
        loop, timer = QEventLoop(), QTimer(interval=5)
        end = time.monotonic() + seconds
        timer.timeout.connect(
            lambda: loop.quit() if condition() or time.monotonic() > end else None)
        timer.start()
        loop.exec()
        timer.stop()

    def wait_for(self, condition, seconds=20):
        self.run_window(condition, seconds)
        self.assertTrue(condition(), f"timeout: {self.where()}")
        self.check_yellow()

    def where(self) -> str:
        """The text of the current screen."""
        return " | ".join(w.accessibleName() for w in
                          self.window_.screens.currentWidget().findChildren(self.app.QLabel)
                          if w.isVisible() and w.accessibleName())

    def wait_until(self, text: str) -> str:
        self.wait_for(lambda: text in self.where())
        return self.where()

    def check_yellow(self):
        """The one rule: never more than one yellow button."""
        yellow = [b for b in self.window_.screens.currentWidget().findChildren(
                      self.app.QPushButton)
                  if b.isVisible() and b.property("role") == "next"]
        self.assertLessEqual(len(yellow), 1)
        return yellow

    def press_yellow(self, text: str):
        yellow = self.check_yellow()
        self.assertEqual([b.text() for b in yellow], [text])
        yellow[0].click()

    def check_room(self):
        """No text may be cut off. Every system draws letters a bit differently."""
        from PySide6.QtGui import QFontMetrics
        self.run_window(lambda: False, .1)      # everything has to find its place
        screen = self.window_.screens.currentWidget()
        for text in screen.findChildren(self.app.QLabel):
            if text.isVisible() and text.text():
                needed = (text.heightForWidth(text.width()) if text.wordWrap()
                          else text.sizeHint().height())
                self.assertLessEqual(needed, text.height() + 1, text.text())
                if not text.wordWrap():
                    self.assertLessEqual(text.sizeHint().width(), text.width() + 1,
                                         text.text())
        for button in screen.findChildren(self.app.QAbstractButton):
            if not button.isVisible():
                continue
            if not isinstance(button, self.app.PrintButton):
                self.assertLessEqual(button.sizeHint().width(), button.width() + 1,
                                     button.text())
                continue
            font = self.app.QFont(button.font())
            for text, size, bold in ((button.title, 24, True),
                                     (button.text_below, 17, False),
                                     (button.note + "xx", 17, False)):
                font.setPixelSize(size)
                font.setBold(bold)
                width = QFontMetrics(font).horizontalAdvance(text)
                self.assertLess(width * 1.05, button.width() - 36, text)

    def shot(self, name: str):
        self.check_room()
        folder = os.environ.get("FOLDERBUDDY_SCREENSHOTS")
        if folder:
            self.run_window(lambda: False, .4)
            Path(folder).mkdir(parents=True, exist_ok=True)
            self.window_.grab().save(str(Path(folder, f"{name}.png")))


class TestWindow(WindowTests):

    def test_iphone(self):
        self.photos(self.camera_roll, 14)
        window = self.window("delay=0.1,icloud=1")
        self.shot("1 Start")
        self.wait_for(lambda: window.start.phone.note)
        self.shot("2 Start mit iPhone")
        window.start.phone.click()
        self.shot("3 iPhone")
        text = self.wait_until("14 neue Fotos")
        self.assertIn("iCloud-Fotos eingeschaltet", text)
        self.shot("4 Gefunden")
        self.press_yellow("Jetzt übertragen")
        self.assertEqual(window.screen_name, "TransferScreen")
        text = self.wait_until("Fertig!")
        self.assertIn("14 Fotos sind jetzt auf dem Mac.", text)
        self.assertEqual(len(self.tree()), 14)
        self.assertEqual(len(list(self.camera_roll.iterdir())), 14)
        self.assertEqual(len(window.message.print.photos), 3)
        self.shot("5 Fertig")
        self.press_yellow("Fotos ansehen")
        self.assertEqual(self.opened, [self.dest])
        # Once more: nothing new.
        window.message.other.click()
        window.start.phone.click()
        self.wait_until("Alles schon auf dem Mac")

    def test_nothing_stays_behind_without_a_word(self):
        """Whoever reads "Fertig!" may delete the photos on the phone."""
        self.photos(self.camera_roll, 2)
        make(self.camera_roll / "IMG_3.WEBP", b"RIFF....WEBP from a website")
        make(self.camera_roll / "IMG_4.AVIF", b"....ftypavif")
        make(self.camera_roll / "IMG_1.AAE", b"only says what was edited")
        window = self.window("delay=0.02,icloud=1")
        window.start.phone.click()
        text = self.wait_until("4 neue Fotos")
        self.assertIn("nur in der iCloud liegen", text)
        self.assertNotIn("kennt", text)
        window.show_start()

        make(self.camera_roll / "IMG_5.XYZ", b"a type that doesn't exist yet")
        window.close()
        window = self.window("delay=0.02,icloud=1")
        window.start.phone.click()
        self.wait_until("4 neue Fotos")
        self.press_yellow("Jetzt übertragen")
        text = self.wait_until("Fertig!")
        self.assertIn("nur in der iCloud liegen", text)
        self.assertIn("Eine Datei bleibt nur auf dem iPhone, weil FolderBuddy sie "
                      "nicht kennt: IMG_5.XYZ", text)
        self.shot("13 Fertig mit Hinweis")
        self.assertEqual({p.suffix for p in fb.walk_files(self.dest)},
                         {".JPG", ".WEBP", ".AVIF"})

    def test_cable_pulled_and_plugged_in_again(self):
        self.photos(self.camera_roll, 6)
        window = self.window("delay=0.02,unplug=2")
        window.start.phone.click()
        self.wait_until("6 neue Fotos")
        self.press_yellow("Jetzt übertragen")
        text = self.wait_until("nicht mehr verbunden")
        self.assertIn("2 Fotos sind schon sicher auf dem Mac", text)
        self.shot("6 Kabel weg")
        self.press_yellow("Weiter übertragen")
        self.wait_until("Schließ dein iPhone an")

    def test_photo_taken_while_the_phone_is_plugged_in(self):
        self.photos(self.camera_roll, 2)
        window = self.window()
        window.start.phone.click()
        self.wait_until("2 neue Fotos")
        extra = [(f.id, f.name, f.size, f.when) for f in window.phone.files]
        extra.append((99, "IMG_3.JPG", 1234, None))
        window.phone._handle({"type": "ready", "icloud": False, "files": extra})
        self.wait_until("3 neue Fotos")
        # Cable pulled before pressing the button: back to "plug it in".
        window.phone._handle({"type": "gone"})
        self.wait_until("Schließ dein iPhone an")

    def test_quitting_in_the_middle(self):
        """No half-copied file may stay behind."""
        self.photos(self.camera_roll, 30)
        window = self.window("delay=0.3")
        window.start.phone.click()
        self.wait_until("30 neue Fotos")
        self.press_yellow("Jetzt übertragen")
        self.wait_until("Foto 3 von 30")

        class Box(self.app.QMessageBox):    # presses "Beenden"
            def exec(self): pass
            def clickedButton(self): return self.buttons()[1]
        with patch.object(self.app, "QMessageBox", Box):
            self.assertTrue(window.close())
        self.assertTrue(window.idle.is_set())
        self.assertFalse(list(self.dest.rglob("*.partial")))
        self.assertLess(0, len(self.tree()))

    def test_no_stray_windows(self):
        self.window().show_settings()
        self.run_window(lambda: False, .2)
        visible = [w for w in self.qt.topLevelWidgets() if w.isVisible()]
        self.assertEqual(visible, [self.window_])

    def test_downloads(self):
        self.photos(self.home / "Downloads" / "iCloud-Fotos", 5)
        self.photos(self.home / "Downloads", 1, start=20)
        window = self.window()
        window.start.computer.click()
        self.wait_for(lambda: window.screen_name == "DownloadsScreen")
        self.shot("7 Downloads")
        rows = [window.downloads.rows.itemAt(i).widget() for i in range(2)]
        self.assertEqual({r.text() for r in rows}, {"iCloud-Fotos", "Einzelne Fotos"})
        next(r for r in rows if r.text() == "iCloud-Fotos").click()
        self.wait_until("5 neue Fotos")
        # Back goes to the list, not to the start.
        window.message.back.click()
        self.assertEqual(window.screen_name, "DownloadsScreen")
        next(r for r in rows if r.text() == "iCloud-Fotos").click()
        self.shot("8 Ordner")
        self.press_yellow("Jetzt übertragen")
        self.wait_until("5 Fotos sind jetzt auf dem Mac.")
        self.assertEqual(len(self.tree()), 5)
        self.assertTrue((self.home / "Downloads" / "iCloud-Fotos" / "IMG_1.JPG").exists())

    def test_no_downloads(self):
        make(self.home / "Downloads" / "Rechnung.pdf", b"%PDF")
        window = self.window()
        window.start.computer.click()
        self.wait_until("In „Downloads“ sind keine Fotos")
        self.shot("9 Keine Downloads")

    def test_download_still_running(self):
        downloads = self.home / "Downloads"
        make(downloads / "iCloud-Fotos.zip.download" / "iCloud-Fotos.zip", b"PK half")
        window = self.window()
        window.start.computer.click()
        self.wait_until("Der Download läuft noch")
        self.shot("14 Download läuft")
        self.photos(downloads / "Urlaub", 2)
        self.press_yellow("Noch einmal nachsehen")
        self.wait_for(lambda: window.screen_name == "DownloadsScreen")
        self.assertIn("Ein Download läuft noch, der fehlt hier.", self.where())
        shutil.rmtree(downloads / "iCloud-Fotos.zip.download")
        window.show_downloads()
        self.wait_for(lambda: window.screen_name == "DownloadsScreen")
        self.assertNotIn("läuft noch", self.where())

    def test_no_access(self):
        window = self.window()
        with patch.object(sources, "find_downloads", side_effect=PermissionError):
            window.start.computer.click()
            self.wait_until("FolderBuddy darf den Ordner nicht öffnen")
        window.message.other.click()        # allowed in the meantime
        self.wait_until("In „Downloads“ sind keine Fotos")

    def test_double_click(self):
        """The second click must not press what the next screen has there."""
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest
        self.photos(self.root / "in", 2)
        window = self.window()
        window.use_paths([self.root / "in"])
        self.wait_until("2 neue Fotos")
        yellow = window.message.yellow
        spot = yellow.mapTo(window, yellow.rect().center())

        def click():
            target = window.childAt(spot) or window
            QTest.mouseClick(target, Qt.MouseButton.LeftButton,
                             pos=target.mapFrom(window, QPoint(spot)))
        window.go(window.message)           # the screen has just appeared
        click()
        window.press_next()                 # the Return key
        self.assertFalse(window.transferring)
        self.wait_for(lambda: not window.settle.isActive())
        click()
        self.assertTrue(window.transferring)
        click()                             # "Abbrechen" is near by now
        window.press_next()
        self.wait_until("2 Fotos sind jetzt auf dem Mac.")

    def test_dropped_zip_and_files(self):
        self.photos(self.root / "in", 3)
        archive = self.root / "Fotos.zip"
        with zipfile.ZipFile(archive, "w") as z:
            for path in (self.root / "in").iterdir():
                z.write(path, path.name)
        window = self.window()
        window.use_paths([archive])
        self.wait_until("3 neue Fotos")
        self.press_yellow("Jetzt übertragen")
        self.wait_until("Fertig!")
        window.use_paths(sorted((self.root / "in").iterdir()))
        self.wait_until("Alles schon auf dem Mac")
        window.use_paths([make(self.root / "kaputt.zip", b"no zip")])
        self.wait_until("Diese ZIP-Datei ist beschädigt")
        (self.root / "leer").mkdir()
        window.use_paths([self.root / "leer"])
        self.wait_until("Hier sind keine Fotos")

    def test_one_photo_is_singular(self):
        self.photos(self.root / "in", 1)
        window = self.window()
        window.use_paths([self.root / "in"])
        self.wait_until("1 neues Foto")
        self.press_yellow("Jetzt übertragen")
        self.wait_until("1 Foto ist jetzt auf dem Mac.")

    def test_file_that_cannot_be_copied(self):
        self.photos(self.camera_roll, 4)
        window = self.window("delay=0.02,fail=IMG_3")
        window.start.phone.click()
        self.wait_until("4 neue Fotos")
        with patch.object(sources.time, "sleep", lambda s: None):
            self.press_yellow("Jetzt übertragen")
            text = self.wait_until("Fast alles hat geklappt")
        self.assertIn("3 Fotos sind auf dem Mac. Eine Datei ließ sich nicht", text)
        self.assertIn("IMG_3.JPG", text)
        self.shot("10 Eine Datei fehlt")

    def test_cancel(self):
        self.photos(self.camera_roll, 30)
        window = self.window("delay=0.3")
        window.start.phone.click()
        self.wait_until("30 neue Fotos")
        self.press_yellow("Jetzt übertragen")
        self.wait_until("Foto 3 von 30")
        window.transfer.stop.click()
        self.assertIn("Wird abgebrochen", self.where())
        self.wait_until("Den Rest kannst du jederzeit nachholen.")
        self.assertLess(0, len(self.tree()))
        self.assertLess(len(self.tree()), 30)

    def test_not_enough_space(self):
        self.photos(self.root / "in", 2)
        window = self.window()
        window.use_paths([self.root / "in"])
        self.wait_until("2 neue Fotos")
        with patch.object(sources.shutil, "disk_usage",
                          lambda _p: shutil._ntuple_diskusage(10, 10, 0)):
            self.press_yellow("Jetzt übertragen")
            self.wait_until("Auf dem Mac ist zu wenig Platz")

    def test_first_start_asks_for_the_destination(self):
        (self.app.data_folder() / "folderbuddy.ini").unlink()
        drive = self.pretend_drives()
        window = self.window()
        self.assertIn("Wohin sollen deine Fotos?", self.where())
        self.assertIn("Das kannst du später alles noch ändern.", self.where())
        self.assertIn("Das ist auf diesem Mac.", self.where())
        self.assertFalse(window.settings_screen.cancel.isVisible())
        # Whoever picks the whole drive doesn't want year folders all over it.
        self.assertEqual(self.choose(drive), "")
        self.assertEqual(window.settings_screen.dest.text(), str(drive / "Fotos"))
        self.assertIn("Das ist auf der Festplatte „Backup“.", self.where())
        self.shot("16 Einmal einrichten")
        self.press_yellow("Speichern")
        self.assertIn("kommen nach: Backup › Fotos", self.where())
        window.close()
        self.assertEqual(self.window().screen_name, "StartScreen")

    def test_wrong_folder_can_be_put_right(self):
        """Without knowing that a Mac hides the settings in the menu bar."""
        wrong, right = self.home / "Pictures" / "Falsch", self.pretend_drives()
        wrong.mkdir(parents=True)
        self.app.save_settings({**self.app.defaults(), "dest": str(wrong),
                                "year_suffix": "Mama"})
        window = self.window()
        self.assertIn("Deine Fotos kommen nach: Bilder › Falsch", self.where())
        self.assertTrue(window.start.change.isVisible())
        self.shot("1 Start")
        self.assertEqual(self.choose(wrong, window.start.change.click), "")
        for folder, objection in ((self.home, "nur für die Fotos"), (None, "")):
            self.assertIn(objection, self.choose(folder, window.start.change.click))
            self.assertIn("Bilder › Falsch", self.where())
        self.assertEqual(self.choose(right, window.start.change.click), "")
        self.assertIn("Deine Fotos kommen nach: Backup › Fotos", self.where())
        saved = self.app.load_settings()
        self.assertEqual((saved["dest"], saved["year_suffix"]),
                         (str(right / "Fotos"), "Mama"))
        links = [b for b in window.start.findChildren(self.app.QPushButton)
                 if b.text() == "Einstellungen" and b.isVisible()]
        links[0].click()
        self.assertEqual(window.screen_name, "SettingsScreen")

    @unittest.skipUnless(sys.platform == "darwin", "needs a Mac")
    def test_settings_in_the_menu_bar(self):
        """In a process of its own. macOS has just one item for the settings of
        an app, and here it may belong to the window of an earlier test."""
        code = """if True:
            import app, sys
            from AppKit import NSApp, NSEvent
            from PySide6.QtCore import QTimer
            qt = app.create_app()
            window = app.Window()
            window.show()

            def settings():
                bar = NSApp.mainMenu()
                for i in range(bar.numberOfItems()):
                    menu = bar.itemAtIndex_(i).submenu()
                    for k in range(menu.numberOfItems() if menu else 0):
                        if str(menu.itemAtIndex_(k).title()).startswith("Einstellungen"):
                            return menu, k

            def by_mouse():
                menu, k = settings()
                before = menu.itemAtIndex_(k).isEnabled()
                menu.update()       # what macOS does when somebody opens the menu
                item = menu.itemAtIndex_(k)
                print("enabled", before, "then", item.isEnabled(), item.action(),
                      file=sys.stderr)
                menu.performActionForItemAtIndex_(k)

            def by_key():
                print("mouse:", window.screen_name)
                window.show_start()
                key = NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
                    10, (0, 0), 1 << 20, 0, 0, None, ",", ",", False, 43)
                print("taken", NSApp.mainMenu().performKeyEquivalent_(key), file=sys.stderr)
            QTimer.singleShot(1500, by_mouse)
            QTimer.singleShot(3500, by_key)
            QTimer.singleShot(5500, qt.quit)
            qt.exec()
            print("keyboard:", window.screen_name)
            window.close()
        """
        done = subprocess.run([sys.executable, "-c", code], capture_output=True,
                              text=True, timeout=80, cwd=fb.APP_DIR)
        print("menu bar:", done.stdout.split(), done.stderr.strip()[-600:], flush=True)
        if done.stdout.split() != ["mouse:", "SettingsScreen",
                                   "keyboard:", "SettingsScreen"]:
            # Not worth holding back a new version: the way that people find is
            # on the start screen, see test_wrong_folder_can_be_put_right.
            self.skipTest("the menu bar doesn't react, see above")

    def test_external_drive(self):
        drive = self.pretend_drives()
        self.app.save_settings({**self.app.defaults(), "dest": str(drive / "Fotos")})
        self.dest = drive / "Fotos"
        self.photos(self.camera_roll, 3)
        unplugged = drive.with_name(".unplugged")
        window = self.window()
        window.start.phone.click()
        self.wait_until("3 neue Fotos")
        self.press_yellow("Jetzt übertragen")
        text = self.wait_until("3 Fotos sind jetzt auf „Backup“.")
        self.assertIn("die Festplatte erst nach dem Auswerfen", text)
        self.assertEqual(len(self.tree()), 3)
        self.shot("17 Fertig auf der Festplatte")
        # Some photo from the drive is still open.
        with patch.object(self.app, "eject", side_effect=self.app.StillInUse):
            self.press_yellow("Festplatte auswerfen")
            self.wait_until("„Backup“ wird noch benutzt")
            self.shot("18 Noch benutzt")
        with patch.object(self.app, "eject", lambda d: move(d, unplugged)):
            self.press_yellow("Noch einmal versuchen")
            self.wait_until("Festplatte jetzt abziehen")
        self.shot("19 Abziehen")
        window.message.other.click()
        self.assertIn("„Backup“ ist gerade nicht angeschlossen", self.where())
        # The drive is asked for before the phone is read, not after.
        window.start.phone.click()
        self.assertIn("Die Festplatte „Backup“ fehlt", self.where())
        self.shot("11 Festplatte fehlt")
        move(unplugged, drive)     # nobody has to press anything
        self.wait_until("Alles schon auf „Backup“")
        self.assertEqual([b.text() for b in self.check_yellow()],
                         ["Festplatte auswerfen"])

    def test_drive_pulled_right_after_the_last_photo(self):
        """It may not have been written to the end by then."""
        drive = self.pretend_drives()
        self.app.save_settings({**self.app.defaults(), "dest": str(drive / "Fotos")})
        self.photos(self.root / "in", 2)
        window = self.window()
        window.use_paths([self.root / "in"])
        self.wait_until("2 neue Fotos")
        unplugged = drive.with_name(".unplugged")
        with patch.object(self.app.os, "sync", lambda: move(drive, unplugged),
                          create=True), \
                patch.object(fb, "_wait_until_written") as wait:
            self.press_yellow("Jetzt übertragen")
            self.wait_until("Die Festplatte „Backup“ fehlt")
        self.assertEqual(wait.call_count, 2)
        move(unplugged, drive)
        self.wait_until("Alles schon auf „Backup“")

    def test_drive_pulled_just_before_the_first_photo(self):
        drive = self.pretend_drives()
        self.app.save_settings({**self.app.defaults(), "dest": str(drive / "Fotos")})
        self.photos(self.root / "in", 2)
        window = self.window()
        window.use_paths([self.root / "in"])
        self.wait_until("2 neue Fotos")

        def disk_usage(_path):
            move(drive, drive.with_name(".unplugged"))
            raise FileNotFoundError
        with patch.object(sources.shutil, "disk_usage", disk_usage):
            self.press_yellow("Jetzt übertragen")
            self.wait_until("Die Festplatte „Backup“ fehlt")

    @unittest.skipIf(os.name == "nt", "ejected in another way there")
    def test_ejecting(self):
        drive = self.pretend_drives()
        answers = []

        def diskutil(command, **_):
            self.assertEqual(command, ["/usr/sbin/diskutil", "eject", str(drive)])
            return subprocess.CompletedProcess(command, answers.pop(0), "", "busy")
        with patch.object(self.app.subprocess, "run", diskutil), \
                patch.object(self.app.time, "sleep"):
            answers[:] = [1, 1, 0]      # macOS had a look at the photos first
            self.app.eject(drive)
            self.assertEqual(answers, [])
            answers[:] = [1] * 4
            with self.assertRaises(self.app.StillInUse):
                self.app.eject(drive)
            drive.rmdir()
            self.app.eject(drive)       # it's unplugged already

    def test_drive_that_can_only_be_read(self):
        drive = self.pretend_drives()
        window = self.window()
        with patch.object(self.app, "is_read_only", lambda d: d == drive):
            window.show_settings()
            self.assertIn("NTFS", self.choose(drive))
            self.assertEqual(window.settings_screen.dest.text(), str(self.dest))
            # It could be written to when it was chosen.
            window.settings["dest"] = str(drive / "Fotos")
            window.show_downloads()
            self.assertIn("NTFS", self.wait_until("Auf „Backup“ lässt sich nichts"))
            self.shot("20 Nur lesen")

    def test_drive_pulled_in_the_middle(self):
        drive = self.pretend_drives()
        self.app.save_settings({**self.app.defaults(), "dest": str(drive / "Fotos")})
        self.dest = drive / "Fotos"
        self.photos(self.camera_roll, 30)
        window = self.window("delay=0.1")
        window.start.phone.click()
        self.wait_until("30 neue Fotos")
        self.press_yellow("Jetzt übertragen")
        self.wait_until("Foto 15 von 30")
        unplugged = move(drive, drive.with_name(".unplugged"))
        self.wait_until("Die Festplatte „Backup“ fehlt")
        self.assertFalse(drive.exists())    # nothing may land on the Mac instead
        move(unplugged, drive)
        text = self.wait_until("neue Fotos")
        self.assertIn("hast du schon auf „Backup“", text)
        self.press_yellow("Jetzt übertragen")
        self.wait_until("Fertig!")
        self.assertEqual(len(self.tree()), 30)

    def test_photo_folder_renamed_or_gone(self):
        self.photos(self.camera_roll, 3)
        window = self.window()
        window.start.phone.click()
        self.wait_until("3 neue Fotos")
        self.press_yellow("Jetzt übertragen")
        self.wait_until("3 Fotos sind jetzt auf dem Mac.")
        # Renamed: just go on with it.
        new = move(self.dest, self.dest.with_name("Meine 100 % Fotos"))
        window.show_device("phone")
        self.wait_until("Alles schon auf dem Mac")
        self.assertEqual(self.app.load_settings()["dest"], str(new))
        self.assertFalse(self.dest.exists())
        # Put somewhere else: ask, instead of copying everything again.
        elsewhere = move(new, self.home / "Meine 100 % Fotos")
        window.show_device("phone")
        self.wait_until("Der Ordner „Meine 100 % Fotos“ ist weg")
        self.shot("15 Ordner weg")
        move(elsewhere, new)
        self.press_yellow("Noch einmal versuchen")
        self.wait_until("Alles schon auf dem Mac")
        shutil.rmtree(new)
        window.show_device("phone")
        self.wait_until("Der Ordner „Meine 100 % Fotos“ ist weg")
        window.message.other.click()        # "Neuen Ordner anfangen"
        self.wait_until("3 neue Fotos")

    def test_settings_refuse_nonsense(self):
        window = self.window()
        window.show_settings()
        screen = window.settings_screen
        self.assertTrue(screen.dest.isReadOnly())
        good = self.home / "Pictures" / "Sammlung"
        good.mkdir(parents=True)
        for folder in (self.home, Path(self.home.anchor), self.home / "Downloads",
                       self.home / "Downloads" / "Urlaub"):
            self.assertIn("nur für die Fotos", self.choose(folder), folder)
        with patch.object(self.app, "may_write", lambda _folder: False):
            self.assertIn("nichts speichern", self.choose(good))
        self.assertEqual(screen.dest.text(), str(self.dest))
        self.assertEqual(self.choose(good), "")
        self.assertEqual(screen.dest.text(), str(good))
        screen.suffix.setText("../Ma/ma: neu? ")
        self.press_yellow("Speichern")
        self.assertEqual(window.settings["year_suffix"], "Mama neu")
        # Version 1.0 let people type anything.
        fb.save_settings({**window.settings, "dest": "abc"},
                         self.app.data_folder() / "folderbuddy.ini")
        self.assertEqual(self.app.load_settings()["dest"], str(self.dest))

    def test_settings(self):
        window = self.window()
        window.show_settings()
        screen = window.settings_screen
        self.assertEqual(screen.dest.text(), str(self.dest))
        screen.suffix.setText("Mama")
        screen.months.setCurrentIndex(screen.months.findData("number"))
        self.assertIn(f"{datetime.now().year}_Mama", self.where())
        self.shot("12 Einstellungen")
        self.press_yellow("Speichern")
        self.assertEqual(self.app.load_settings(), {
            "dest": str(self.dest), "year_suffix": "Mama", "month_style": "number",
            "copy": True, "drive": self.app.load_settings()["drive"]})

    def test_previews_are_the_right_way_up(self):
        """iPhones store portrait photos lying on their side, plus a note."""
        self.photos(self.root, 1)
        jpg = self.root / "IMG_1.JPG"
        side = b"II*\0" + struct.pack("<IHHHIII", 8, 1, 0x0112, 3, 1, 6, 0)
        data = jpg.read_bytes()
        data = data[:2] + b"\xff\xe1" + struct.pack(">H", len(side) + 8) \
            + b"Exif\0\0" + side + data[data.index(b"\xff\xdb"):]
        portrait = make(self.root / "portrait.jpg", data)
        image = self.app.preview(portrait)
        self.assertGreater(image.height(), image.width())
        if sys.platform == "darwin":
            heic = self.root / "portrait.heic"
            subprocess.run(["sips", "-s", "format", "heic", str(portrait),
                            "--out", str(heic)], check=True, capture_output=True)
            image = self.app.preview(heic)
            self.assertGreater(image.height(), image.width())

    def test_wording(self):
        amount = self.app.amount
        self.assertEqual(amount(57, 3, new=True), "57 neue Fotos und 3 Videos")
        self.assertEqual(amount(1, 1, new=True), "1 neues Foto und 1 Video")
        self.assertEqual(amount(0, 1, new=True), "1 neues Video")
        self.assertEqual(amount(1234, 0), "1.234 Fotos")
        self.assertEqual(self.app.readable(self.home / "Pictures" / "Fotos"),
                         "Bilder › Fotos")


class RealDrive:
    """A mounted disk image is an external drive as far as macOS can tell."""

    DRIVE = Path("/Volumes/FB-TEST")

    def make_drive(self, filesystem: str) -> None:
        self.image = self.root / f"{filesystem}.sparseimage"    # takes no space
        self._hdiutil("create", "-ov", "-type", "SPARSE", "-size", "2g",
                      "-fs", filesystem,
                      "-volname", self.DRIVE.name, str(self.image))
        self.addCleanup(self.pull)
        self.plug_in()

    def plug_in(self, *options: str) -> None:
        self._hdiutil("attach", *options, str(self.image))

    def pull(self) -> None:
        """Without ejecting it first."""
        for _ in range(10):     # macOS may be having a look at the new files
            if not os.path.ismount(self.DRIVE):
                return
            subprocess.run(["hdiutil", "detach", "-force", str(self.DRIVE)],
                           capture_output=True, timeout=120)
            time.sleep(.5)
        users = subprocess.run(["lsof", "+f", "--", str(self.DRIVE)],
                               capture_output=True, text=True, timeout=60)
        self.fail(f"{self.DRIVE} is still in use by\n{users.stdout}")

    def _hdiutil(self, *args: str) -> None:
        for _ in range(6):      # now and then it's "busy"
            done = subprocess.run(["hdiutil", *args], capture_output=True, text=True,
                                  timeout=60)
            if done.returncode == 0:
                return
            time.sleep(2)
        self.fail(done.stdout + done.stderr)


@unittest.skipUnless(sys.platform == "darwin", "needs a Mac")
class TestDriveFormats(RealDrive, TempDirs):
    """External drives usually come as exFAT, USB sticks as FAT32."""

    @patch.object(fb, "DATES_WITHOUT_EXIFTOOL", True)
    def test_formats(self):
        for filesystem in ("ExFAT", "MS-DOS FAT32", "APFS"):
            with self.subTest(filesystem):
                self.pull()     # the one before
                self.make_drive(filesystem)
                self.dest = self.DRIVE / "Fotos"
                folder = self.root / f"in {filesystem}"
                names = ["IMG_1.HEIC", "IMG_2.JPG", "Übung ä.JPG", "Wo? 12:30 *.JPG"]
                for i, name in enumerate(names):
                    path = make(folder / name, jpeg(f"2026:03:{i + 1:02d} 10:00:00",
                                                    name.encode()),
                                datetime(2026, 3, i + 1, 10, 0, 1, 234567))
                    path.chmod(0o600)
                    # What Safari and Finder like to attach to a file.
                    subprocess.run(["xattr", "-w", "com.apple.quarantine",
                                    "0083;658;Safari;", str(path)], check=True)
                os.chflags(folder / "IMG_2.JPG", stat.UF_HIDDEN)
                source = sources.FolderSource.from_folder(folder)
                with fb.Importer(self.dest, month_style="german", lazy=True,
                                 careful=True) as importer:
                    result = sources.transfer(source, source.items(), importer)
                self.assertEqual((result.total, result.failed), (len(names), []))
                before = self.tree()
                self.pull()
                self.plug_in()
                self.assertEqual(self.tree(), before, filesystem)
                # Everything is known. On FAT32 it can take a second look for
                # that: after pulling the drive, the dates of the files are gone.
                unread = None if "FAT32" in filesystem else AssertionError
                with patch.object(fb, "compute_hash", side_effect=unread,
                                  wraps=fb.compute_hash), \
                        fb.Importer(self.dest, lazy=True) as importer:
                    self.assertEqual(sources.check(source, importer).new, [])


    @patch.object(fb, "DATES_WITHOUT_EXIFTOOL", True)
    def test_pulling_the_drive_never_leaves_a_broken_photo(self):
        self.make_drive("ExFAT")
        self.dest = self.DRIVE / "Fotos"
        folder = self.root / "in"
        for i in range(24):
            make(folder / f"IMG_{i}.JPG",
                 jpeg("2026:03:08 10:00:00", os.urandom(6_000_000 + i)))
        source = sources.FolderSource.from_folder(folder)
        counts = []

        def transfer() -> None:
            with fb.Importer(self.dest, lazy=True, careful=True) as importer:
                sources.transfer(source, sources.check(source, importer).new, importer)

        def arrived() -> list[Path]:
            """Every file with its final name has to be the photo, all of it."""
            photos = [p for p in fb.walk_files(self.dest) if p.suffix != ".partial"]
            for path in photos:
                self.assertEqual(path.read_bytes(), (folder / path.name).read_bytes())
            return photos
        for delay in (.1, .15, .2, .3, .4, .5):
            hand = threading.Timer(delay, self.pull)
            hand.start()
            try:
                transfer()
            except (OSError, sources.DestinationGone):
                pass
            hand.join()
            self.plug_in()
            counts.append(len(arrived()))
        print("photos after each time the drive was pulled:", counts, flush=True)
        transfer()
        self.assertEqual(len(arrived()), 24)


    @patch.object(fb, "DATES_WITHOUT_EXIFTOOL", True)
    def test_moving_never_loses_a_photo(self):
        """"Verschieben" deletes the original: it may only do that once the drive
        would still have the photo if somebody pulled it that very moment."""
        # FAT32 itself doesn't survive it for long if the drive is pulled in the
        # middle of writing. There's nothing that an app could do about that.
        rounds = [("MS-DOS FAT32", None)] * 3 + [
            ("ExFAT", delay) for delay in (None, .05, .1, .2, .4)]
        now = None
        for filesystem, delay in rounds:
            if filesystem != now:
                self.pull()
                self.make_drive(filesystem)
                now = filesystem
            self.dest = self.DRIVE / f"Fotos {delay} {time.monotonic_ns()}"
            folder = self.root / "in" / self.dest.name
            photos = {}
            for i in range(12):
                path = make(folder / f"IMG_{i}.JPG",
                            jpeg("2026:03:08 10:00:00", os.urandom(300_000 + i)))
                photos[path.name] = path.read_bytes()
            source = sources.FolderSource.from_folder(folder, keep_originals=False)
            hand = threading.Timer(delay or 0, self.pull)
            if delay:
                hand.start()
            try:
                with fb.Importer(self.dest, lazy=True, careful=True) as importer:
                    sources.transfer(source, source.items(), importer)
            except (OSError, sources.DestinationGone):
                pass
            hand.join() if delay else self.pull()
            self.plug_in()
            there = {p.name: p.read_bytes() for p in fb.walk_files(self.dest)
                     if p.suffix != ".partial"} if self.dest.is_dir() else {}
            still_here = {p.name for p in folder.iterdir()}
            print(f"{filesystem}, pulled after {delay or 'everything'}: "
                  f"{len(there)} on the drive, "
                  f"{len(still_here)} originals left", flush=True)
            for name, content in photos.items():
                if name in there:
                    self.assertEqual(there[name], content)
                else:
                    self.assertIn(name, still_here, "lost")


@unittest.skipUnless(sys.platform == "darwin", "needs a Mac")
class TestDrive(RealDrive, WindowTests):

    def setUp(self):
        super().setUp()
        self.make_drive("ExFAT")
        self.dest = self.DRIVE / "Fotos"
        self.app.save_settings({**self.app.defaults(), "dest": str(self.dest)})

    def test_transfer_eject_and_plug_in_again(self):
        self.photos(self.camera_roll, 3)
        window = self.window()
        window.start.phone.click()
        self.wait_until("3 neue Fotos")
        self.press_yellow("Jetzt übertragen")
        self.wait_until("3 Fotos sind jetzt auf „FB-TEST“.")
        with open(next(fb.walk_files(self.dest)), "rb"):    # somebody looks at it
            self.press_yellow("Festplatte auswerfen")
            self.wait_until("„FB-TEST“ wird noch benutzt")
        self.press_yellow("Noch einmal versuchen")
        self.wait_until("Festplatte jetzt abziehen")
        self.assertFalse(os.path.ismount(self.DRIVE))
        window.message.other.click()
        window.start.phone.click()
        self.wait_until("Die Festplatte „FB-TEST“ fehlt")
        self.plug_in()                  # goes on by itself
        self.wait_until("Alles schon auf „FB-TEST“")

    def test_pulled_in_the_middle(self):
        self.photos(self.camera_roll, 30)
        window = self.window("delay=0.1")
        window.start.phone.click()
        self.wait_until("30 neue Fotos")
        self.press_yellow("Jetzt übertragen")
        self.wait_until("Foto 15 von 30")
        self.pull()
        self.wait_until("Die Festplatte „FB-TEST“ fehlt")
        self.plug_in()
        self.wait_until("neue Fotos")
        self.press_yellow("Jetzt übertragen")
        self.wait_until("Fertig!")
        self.assertEqual(len(self.tree()), 30)
        self.assertFalse(list(self.dest.rglob("*.partial")))

    def test_read_only(self):
        self.pull()
        self.plug_in("-readonly")
        window = self.window()
        window.start.phone.click()
        self.wait_until("Auf „FB-TEST“ lässt sich nichts speichern")
        window.show_settings()
        self.assertIn("NTFS", self.choose(self.DRIVE))


if __name__ == "__main__":
    unittest.main(verbosity=2)

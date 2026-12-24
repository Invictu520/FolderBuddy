"""
Tests for what only the app for Windows has: Android phones with their albums,
cameras and memory cards, and drives with letters.

Everything that a stand-in can play runs on every system. The rest needs Windows;
drives are disk images there, which are external drives as far as Windows can tell.
"""

import contextlib
import ctypes
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import devices  # noqa: E402
import devices_windows as dw  # noqa: E402
import main as fb  # noqa: E402
import sources  # noqa: E402
from test_app import (PySide6, TempDirs, WindowTests, jpeg, make, move, movie,  # noqa: E402
                      tiff)

WHEN = datetime(2026, 12, 20, 10, 0)
ON_WINDOWS = os.name == "nt"


def android(phone: Path) -> None:
    """The folders of an Android phone, as Windows shows them."""
    make(phone / "DCIM" / "Camera" / "IMG_20261220_100000.jpg", jpeg("2026:12:20 10:00:00"),
         WHEN)
    make(phone / "DCIM" / "Camera" / "VID_20261221_100000.mp4",
         movie(datetime(2026, 12, 21, 9, tzinfo=timezone.utc)), WHEN + timedelta(days=1))
    make(phone / "DCIM" / "Camera" / "20261222_1" / "burst.jpg",
         jpeg("2026:12:22 10:00:00"), WHEN + timedelta(days=2))
    make(phone / "DCIM" / "Camera" / ".trashed-1-IMG_1.jpg", b"thrown away", WHEN)
    make(phone / "DCIM" / ".thumbnails" / "1.jpg", b"tiny", WHEN)
    make(phone / "DCIM" / "Screenshots" / "Screenshot_20261105.jpg", b"screen one", WHEN)
    make(phone / "Pictures" / "Screenshots" / "Screenshot_20261106.jpg", b"screen 2", WHEN)
    make(phone / "Pictures" / "Poster.jpg", b"loose", WHEN)
    (phone / "Movies" / "Leer").mkdir(parents=True)
    make(phone / "Music" / "Cover.jpg", b"not a photo of mine", WHEN)
    make(phone / "Android" / "data" / "icon.png", b"icon", WHEN)
    whatsapp = phone / "Android" / "media" / "com.whatsapp" / "WhatsApp" / "Media"
    make(whatsapp / "WhatsApp Images" / "IMG-20261001-WA0001.jpg", b"funny", WHEN)
    make(whatsapp / "WhatsApp Images" / "Sent" / "IMG-20261002-WA0001.jpg", b"mine", WHEN)
    make(whatsapp / "WhatsApp Video" / "VID-20261003-WA0001.mp4", b"video", WHEN)
    make(whatsapp / "WhatsApp Stickers" / "sticker.webp", b"sticker", WHEN)


def memory_card(card: Path) -> None:
    """The folders of a Sony camera."""
    for i in (1, 2, 3):
        for ending in ("ARW", "JPG"):
            make(card / "DCIM" / "100MSDCF" / f"DSC0000{i}.{ending}",
                 jpeg(f"2026:12:0{i} 10:00:00", ending.encode() + bytes(200 * i)),
                 datetime(2026, 12, i, 10))
    make(card / "DCIM" / "100MSDCF" / "DSC00004.HIF", b"\0\0\0\x18ftypheixExif\0\0"
         + tiff("2026:12:04 10:00:00"), datetime(2026, 12, 4, 10))
    for name, content in {
        "PRIVATE/M4ROOT/CLIP/C0001.MP4": movie(datetime(2026, 12, 5, 9, tzinfo=timezone.utc)),
        "PRIVATE/M4ROOT/CLIP/C0001M01.XML": b"<xml/>",
        "PRIVATE/M4ROOT/SUB/C0001S03.MP4": b"small copy of the video",
        "PRIVATE/M4ROOT/THMBNL/C0001T01.JPG": b"tiny picture of the video",
        "PRIVATE/SONY/SONYCARD.IND": b"x",
        "AVF_INFO/AVIN0001.INP": b"x",
        "$RECYCLE.BIN/S-1/$R1.JPG": b"thrown away",
        "Musik/cover.jpg": b"not from the camera",
    }.items():
        make(card / name, content, datetime(2026, 12, 5, 10))


@patch.object(dw, "LOOK_SECONDS", 0.01)
class TestWatcher(TempDirs):
    """Our half of the conversation with a phone; a folder plays the phone."""

    def setUp(self):
        super().setUp()
        self.phone = self.root / "phone"
        self.sent = []

    def watch(self, kind="phone", **plan) -> dw.Watcher:
        watcher = dw.connect(lambda **message: self.sent.append(message), kind,
                             dw.FolderDevice(self.phone, plan))
        self.addCleanup(watcher.close)
        return watcher

    def wait_for(self, watcher, kind: str) -> dict:
        end = time.monotonic() + 10
        while not (found := [m for m in self.sent if m["type"] == kind]):
            self.assertLess(time.monotonic(), end, f"no {kind!r} in {self.sent}")
            watcher.wait(.005)
        self.sent.clear()
        return found[-1]

    def names(self, ready: dict) -> dict[str, set[str]]:
        found = {}
        for _number, name, _size, _when, album in ready["files"]:
            found.setdefault(album, set()).add(name)
        return found

    def test_phone_or_camera(self):
        android_, dcim = {"android", "dcim", "download"}, {"dcim", "misc"}
        for number, maker, model, folders, answer in (
                (3, "samsung", "SM-S931B", android_, "phone"),
                (3, "Sony", "XQ-EC54", android_, "phone"),
                (1, "Apple Inc.", "Apple iPhone", dcim, "phone"),
                (1, "Canon Inc.", "Canon EOS R6", dcim, "camera"),
                # These say nothing about themselves, as some do.
                (0, "Sony Corporation", "ILCE-7M4", set(), "camera"),
                (0, "Sony", "DSC-RX100M7", dcim, "camera"),
                (0, "Google", "Pixel 9", android_, "phone"),
                (0, "Google", "Pixel 9", set(), None),          # locked
                (0, "NIKON", "Z 6", dcim, "camera"),
                (2, "Amazon", "Kindle", {"documents"}, "phone")):
            with self.subTest(model):
                self.assertEqual(dw.kind_of(number, maker, model, lambda: folders), answer)

    def test_only_the_camera_at_first(self):
        android(self.phone)
        watcher = self.watch()
        watcher.open()
        ready = self.wait_for(watcher, "ready")
        self.assertEqual(self.names(ready), {"Kamera": {
            "IMG_20261220_100000.jpg", "VID_20261221_100000.mp4", "burst.jpg"}})
        self.assertEqual(ready["albums"], [
            ("Kamera", True), ("Bilder", False), ("Screenshots", False),
            ("WhatsApp", False)])

    def test_other_albums(self):
        android(self.phone)
        watcher = self.watch()
        watcher.open(["Screenshots", "WhatsApp", "gibt es nicht"])
        ready = self.wait_for(watcher, "ready")
        self.assertEqual(self.names(ready), {
            "Screenshots": {"Screenshot_20261105.jpg", "Screenshot_20261106.jpg"},
            "WhatsApp": {"IMG-20261001-WA0001.jpg", "VID-20261003-WA0001.mp4"}})
        # Asked again with one more: what is known isn't read a second time, and
        # the numbers stay the same.
        numbers = {row[1]: row[0] for row in ready["files"]}
        with patch.object(watcher.connection, "entry",
                          side_effect=watcher.connection.entry) as entry:
            watcher.open(["Kamera", "Screenshots", "WhatsApp"])
            ready = self.wait_for(watcher, "ready")
        self.assertEqual({Path(c.args[0]).name for c in entry.call_args_list},
                         {"IMG_20261220_100000.jpg", "VID_20261221_100000.mp4",
                          "20261222_1", "burst.jpg", ".trashed-1-IMG_1.jpg"})
        for row in ready["files"]:
            self.assertEqual(numbers.get(row[1], row[0]), row[0])

    def test_phone_without_android(self):
        """An iPhone on Windows: folders by month, no albums."""
        make(self.phone / "202612__" / "IMG_1.HEIC", b"heic", WHEN)
        make(self.phone / "202611__" / "IMG_2.JPG", b"jpg", WHEN)
        watcher = self.watch()
        watcher.open(["WhatsApp"])          # from the other phone
        ready = self.wait_for(watcher, "ready")
        self.assertEqual(self.names(ready), {"": {"IMG_1.HEIC", "IMG_2.JPG"}})
        self.assertEqual(ready["albums"], [])

    def test_camera_on_the_cable(self):
        memory_card(self.phone)
        watcher = self.watch("camera")
        watcher.open()
        names = self.names(self.wait_for(watcher, "ready"))[""]
        self.assertTrue({"DSC00001.ARW", "DSC00001.JPG", "DSC00004.HIF",
                         "C0001.MP4"} <= names)
        self.assertFalse({"C0001S03.MP4", "C0001T01.JPG"} & names)

    def test_locked_then_unlocked(self):
        android(self.phone)
        (self.phone / ".locked").touch()
        watcher = self.watch()
        watcher.open()
        self.assertTrue(self.wait_for(watcher, "device")["locked"])
        for _ in range(5):
            watcher.wait(.01)
        self.assertEqual([m for m in self.sent if m["type"] != "log"], [])
        (self.phone / ".locked").unlink()
        self.wait_for(watcher, "ready")

    def test_copy(self):
        android(self.phone)
        watcher = self.watch(fail="burst")
        watcher.open()
        files = {row[1]: row for row in self.wait_for(watcher, "ready")["files"]}
        out = self.root / "out"
        out.mkdir()
        number = files["IMG_20261220_100000.jpg"][0]
        watcher.save(number, str(out))
        self.assertEqual(self.wait_for(watcher, "saved")["id"], number)
        self.assertEqual((out / "IMG_20261220_100000.jpg").read_bytes(),
                         jpeg("2026:12:20 10:00:00"))
        with patch.object(dw.time, "sleep"):
            watcher.save(files["burst.jpg"][0], str(out))
            self.assertEqual(self.wait_for(watcher, "failed")["reason"], "Testfehler")
            watcher.save(4711, str(out))
            self.wait_for(watcher, "failed")
        self.assertEqual(os.listdir(out), ["IMG_20261220_100000.jpg"])

    def test_file_that_ends_too_early(self):
        """Half a video with the name of the whole one would be the worst."""
        android(self.phone)
        watcher = self.watch()
        watcher.open()
        files = {row[1]: row for row in self.wait_for(watcher, "ready")["files"]}

        class Short:
            pieces = [b"only this", b""]

            def read(self): return self.pieces.pop(0)
        with patch.object(watcher.connection, "read", lambda _: Short()), \
                patch.object(dw.time, "sleep"):
            watcher.save(files["VID_20261221_100000.mp4"][0], str(self.root))
            self.assertIn("nach 9 von", self.wait_for(watcher, "failed")["reason"])

    def test_cable_pulled(self):
        android(self.phone)
        make(self.phone / "DCIM" / "Camera" / "big.jpg", bytes(1000), WHEN)
        watcher = self.watch(delay=.2)
        watcher.open()
        files = {row[1]: row for row in self.wait_for(watcher, "ready")["files"]}
        watcher.save(files["big.jpg"][0], str(self.root))
        self.wait_for(watcher, "bytes")
        away = move(self.phone, self.root / "away")
        self.wait_for(watcher, "gone")
        move(away, self.phone)             # plugged in again: everything by itself
        ready = self.wait_for(watcher, "ready")
        self.assertEqual({row[1]: row[0] for row in ready["files"]},
                         {name: row[0] for name, row in files.items()})

    def test_cable_pulled_while_reading_the_list(self):
        android(self.phone)
        watcher = self.watch()
        watcher.open()
        with patch.object(dw.FolderDevice, "entry", side_effect=OSError("pulled")):
            while not self.sent or self.sent[-1]["type"] != "reading":
                watcher.wait(0)
            move(self.phone, self.root / "away")
            self.wait_for(watcher, "gone")

    def test_photo_deleted_while_reading_the_list(self):
        android(self.phone)
        watcher = self.watch()
        watcher.open()
        real = dw.FolderDevice.entry

        def entry(device, item):
            if "burst" in item:
                raise FileNotFoundError(item)
            return real(device, item)
        with patch.object(dw.FolderDevice, "entry", entry), patch.object(dw.time, "sleep"):
            ready = self.wait_for(watcher, "ready")
        self.assertEqual(len(ready["files"]), 2)


@patch.object(fb, "DATES_WITHOUT_EXIFTOOL", True)
class TestCards(TempDirs):

    def setUp(self):
        super().setUp()
        self.card = self.root / "card"
        memory_card(self.card)

    def test_sony_card(self):
        source = sources.CardSource.from_cards([self.card])
        importer = self.importer()
        check = sources.check(source, importer)
        # Raw and JPEG of the same picture are one photo.
        self.assertEqual((check.photos, check.videos, len(check.new)), (4, 1, 8))
        result = sources.transfer(source, check.new, importer)
        importer.close()
        self.assertEqual((result.photos, result.videos, result.failed), (4, 1, []))
        self.assertEqual({Path(name).name for name in self.tree()}, {
            "DSC00001.ARW", "DSC00001.JPG", "DSC00002.ARW", "DSC00002.JPG",
            "DSC00003.ARW", "DSC00003.JPG", "DSC00004.HIF", "C0001.MP4"})
        self.assertEqual({str(Path(n).parent) for n in self.tree()},
                         {str(Path("2026", "12_Dezember"))})
        # Nothing on the card is touched, and the second time there's nothing new.
        self.assertEqual(sum(p.is_file() for p in self.card.rglob("*")), 15)
        with patch.object(fb, "compute_hash", side_effect=AssertionError):
            again = sources.check(source, self.importer())
        self.assertEqual((again.new, again.known), ([], 5))

    def test_unknown_files_are_mentioned(self):
        make(self.card / "DCIM" / "100MSDCF" / "DSC00005.NEU", b"a format of the future")
        make(self.card / "DCIM" / "100MSDCF" / "DSC00005.THM", b"nobody needs that")
        self.assertEqual(sources.CardSource.from_cards([self.card]).unknown(),
                         ["DSC00005.NEU"])

    def test_clocks_have_changed(self):
        """Then all dates on the card are an hour off, and nothing else."""
        source = sources.CardSource.from_cards([self.card])
        importer = self.importer()
        sources.transfer(source, source.items(), importer)
        importer.close()
        for path in self.card.rglob("*.*"):
            if path.is_file():
                os.utime(path, (0, path.stat().st_mtime + 3600))
        # Except for this one: same name, same size, another photo.
        other = self.card / "DCIM" / "100MSDCF" / "DSC00001.JPG"
        when = other.stat().st_mtime
        content = other.read_bytes()
        make(other, content[:-1] + b"!", datetime.fromtimestamp(when))
        check = sources.check(source, self.importer())
        self.assertEqual([i.name for i in check.new], ["DSC00001.JPG"])

    def test_card_taken_out(self):
        for i in range(10, 40):
            make(self.card / "DCIM" / "101MSDCF" / f"DSC000{i}.JPG",
                 jpeg("2026:12:06 10:00:00", bytes(i)))
        source = sources.CardSource.from_cards([self.card])
        importer = self.importer()

        def pull(progress):
            if progress.files == 12 and self.card.exists():
                move(self.card, self.root / "away")
        result = sources.transfer(source, source.items(), importer, pull)
        self.assertEqual(result.ended, "unplugged")
        self.assertEqual(len(self.tree()), 12)

    def test_whole_card_as_a_folder(self):
        """"Anderen Ordner auswählen", and then the card itself."""
        names = {p.name for p in sources.FolderSource.from_folder(self.card).paths}
        self.assertIn("DSC00001.ARW", names)
        self.assertFalse(names & {"C0001S03.MP4", "C0001T01.JPG", "$R1.JPG"})

    def test_camera_on_the_cable_reuses_names(self):
        """Same name and size but another date: not the same photo."""
        photo = jpeg("2026:12:20 10:00:00")
        make(self.dest / "2025" / "DSC00001.ARW", photo, datetime(2025, 1, 1))
        camera = devices.Device(kind="camera")
        camera.files = [devices.File(1, "DSC00001.ARW", len(photo), WHEN.timestamp())]
        source = sources.DeviceSource(camera)
        self.assertEqual(sources.check(source, self.importer()).total, 1)
        camera.kind = "phone"               # a phone doesn't do that
        source = sources.DeviceSource(camera)
        self.assertEqual(sources.check(source, self.importer()).total, 0)


@unittest.skipUnless(PySide6, "needs PySide6")
class TestWindowsLook(WindowTests):
    """The app for Windows, with a folder as the phone."""

    LOOK = "windows"

    def setUp(self):
        super().setUp()
        self.phone = self.camera_roll       # not only the camera roll this time
        self.card = self.root / "card"

    def boxes(self) -> dict:
        return {box.property("album"): box for box in self.window_.message.albums.boxes
                if box.isVisible()}

    def ticked(self) -> set[str]:
        return {name for name, box in self.boxes().items() if box.isChecked()}

    def test_phone_from_plugging_in_to_the_end(self):
        window = self.window()
        self.shot("W1 Start")
        window.start.phone.click()
        self.wait_until("Schließ dein Handy an")
        self.shot("W2 Handy anschließen")
        self.phone.mkdir()
        (self.phone / ".locked").touch()
        self.wait_until("Gib jetzt dein Handy frei")
        self.photos(self.phone / "DCIM" / "Camera", 5)
        android(self.phone)
        twice = self.phone / "DCIM" / "Camera" / "IMG_20261220_100000.jpg"
        shutil.copy2(twice, twice.with_name("again.jpg"))
        (self.phone / ".locked").unlink()
        text = self.wait_until("8 neue Fotos und 1 Video")
        self.assertIn("Auf dem Handy bleibt alles, wie es ist.", text)
        self.assertEqual(self.ticked(), {"Kamera"})
        self.shot("W3 Gefunden")
        before = {p: p.stat().st_mtime for p in self.phone.rglob("*")}
        self.press_yellow("Jetzt übertragen")
        text = self.wait_until("Fertig!")
        self.assertIn("7 Fotos und 1 Video sind jetzt auf dem PC.", text)
        self.assertIn("Ein Foto war doppelt und wurde übersprungen.", text)
        self.assertIn("Das Kabel kannst du jetzt abziehen.", text)
        self.assertIn("Nicht dabei: Bilder, Screenshots, WhatsApp", text)
        self.shot("W4 Fertig")
        self.assertEqual(len(self.tree()), 8)
        self.assertEqual({p: p.stat().st_mtime for p in self.phone.rglob("*")}, before)
        # The double isn't new any more. One more photo is taken, without pulling
        # the cable.
        make(self.phone / "DCIM" / "Camera" / "new.jpg", jpeg("2026:12:24 18:00:00"))
        window.message.other.click()
        self.wait_for(lambda: window.start.phone.note == "Ist angeschlossen")
        window.start.phone.click()
        self.wait_until("1 neues Foto")

    def test_albums(self):
        android(self.phone)
        window = self.window()
        window.start.phone.click()
        self.wait_until("2 neue Fotos und 1 Video")
        self.boxes()["WhatsApp"].click()    # hasn't been read yet
        text = self.wait_until("3 neue Fotos und 2 Videos")
        self.assertIn("die du selbst mit WhatsApp verschickt hast", text)
        self.assertEqual(self.ticked(), {"Kamera", "WhatsApp"})
        self.boxes()["Kamera"].click()      # that one has: right away
        self.assertIn("1 neues Foto und 1 Video", self.where())
        self.press_yellow("Jetzt übertragen")
        self.wait_until("Fertig!")
        self.assertEqual({Path(name).name for name in self.tree()},
                         {"IMG-20261001-WA0001.jpg", "VID-20261003-WA0001.mp4"})
        # The next time it starts with the same choice.
        window.close()
        window = self.window()
        window.start.phone.click()
        self.wait_until("Alles schon auf dem PC")
        self.assertEqual(self.ticked(), {"WhatsApp"})
        self.boxes()["WhatsApp"].click()
        self.assertIn("Nichts ausgewählt", self.where())
        self.assertEqual(self.check_yellow(), [])
        self.boxes()["Kamera"].click()
        self.wait_until("2 neue Fotos und 1 Video")

    def test_cable_pulled(self):
        self.photos(self.phone / "DCIM" / "Camera", 30)
        window = self.window("delay=0.1")
        window.start.phone.click()
        self.wait_until("30 neue Fotos")
        self.press_yellow("Jetzt übertragen")
        self.wait_until("Foto 6 von 30")
        away = move(self.phone, self.root / "away")
        text = self.wait_until("Das Handy ist nicht mehr verbunden")
        self.assertIn("schon sicher auf dem PC", text)
        self.shot("W5 Kabel weg")
        self.press_yellow("Weiter übertragen")
        self.wait_until("Schließ dein Handy an")
        move(away, self.phone)
        self.wait_until("hast du schon auf dem PC, die werden übersprungen.")
        self.press_yellow("Jetzt übertragen")
        self.wait_until("Fertig!")
        self.assertEqual(len(self.tree()), 30)

    def test_memory_card(self):
        window = self.window()
        window.start.camera.click()
        self.wait_until("Karte oder Kamera anschließen")
        self.shot("W6 Kamera anschließen")
        away = self.root / "away"
        memory_card(away)
        self.photos(away / "DCIM" / "101MSDCF", 8)
        move(away, self.card)              # plugging it in is enough
        self.wait_until("12 neue Fotos und 1 Video")
        self.shot("W7 Karte gefunden")
        move(self.card, away)              # taken out before pressing the button
        self.wait_until("Karte oder Kamera anschließen")
        move(away, self.card)
        self.wait_until("12 neue Fotos und 1 Video")
        # "Verschieben" is for folders, never for the card of a camera.
        window.settings["copy"] = False
        before = sorted(self.card.rglob("*"))
        self.press_yellow("Jetzt übertragen")
        text = self.wait_until("Fertig!")
        self.assertIn("Die Speicherkarte kannst du jetzt herausnehmen.", text)
        self.assertEqual(sorted(self.card.rglob("*")), before)
        self.assertEqual(len(self.tree()), 16)
        window.message.other.click()
        self.wait_for(lambda: window.start.camera.note == "Karte gefunden")
        window.use_paths([self.card])       # the same card, picked as a folder
        self.assertNotIn("nicht mehr im alten Ordner",
                         self.wait_until("1 neues Foto"))       # Musik/cover.jpg

    def test_card_taken_out_in_the_middle(self):
        self.photos(self.card / "DCIM" / "101MSDCF", 40)
        window = self.window()
        window.start.camera.click()
        self.wait_until("40 neue Fotos")
        real = fb.safe_transfer

        def slow(*args, **kwargs):
            time.sleep(.03)
            return real(*args, **kwargs)
        with patch.object(fb, "safe_transfer", slow):
            self.press_yellow("Jetzt übertragen")
            self.wait_until("Foto 9 von 40")
            away = move(self.card, self.root / "away")
            text = self.wait_until("Die Speicherkarte fehlt")
        self.assertIn("Steck die Karte wieder ein", text)
        self.press_yellow("Weiter übertragen")
        self.wait_until("Karte oder Kamera anschließen")
        move(away, self.card)
        self.wait_until("die werden übersprungen")

    def test_camera_on_the_cable(self):
        memory_card(self.root / "camera")
        window = self.window()
        self.wait_for(lambda: window.start.camera.note == "Ist angeschlossen")
        window.start.camera.click()
        self.wait_until("neue Fotos und 1 Video")
        self.assertEqual(self.boxes(), {})
        self.press_yellow("Jetzt übertragen")
        text = self.wait_until("Fertig!")
        self.assertIn("Das Kabel kannst du jetzt abziehen.", text)

    def test_goes_on_like_the_folders_that_are_there(self):
        """2025_Daniel/March is what the script has made so far."""
        archive = self.home / "Bilder-Daniel"
        for month in ("2025_Daniel/March", "2025_Daniel/April", "2026_Daniel/May",
                      "2024_Urlaub"):
            (archive / month).mkdir(parents=True)
        window = self.window()
        self.assertEqual(self.choose(archive, window.start.change.click), "")
        settings = self.app.load_settings()
        self.assertEqual((settings["year_suffix"], settings["month_style"]),
                         ("Daniel", "name"))
        android(self.phone)
        window.start.phone.click()
        self.wait_until("neue Fotos")
        self.press_yellow("Jetzt übertragen")
        self.wait_until("Fertig!")
        self.assertEqual(len(list((archive / "2026_Daniel" / "December").iterdir())), 3)
        # The same in the settings, where it can be seen and changed.
        window.show_settings()
        screen = window.settings_screen
        empty = self.home / "Leer"
        empty.mkdir()
        self.choose(empty)
        self.assertEqual(screen.suffix.text(), "Daniel")    # nothing to go by
        screen.suffix.setText("")
        self.choose(archive)
        self.assertEqual((screen.suffix.text(), screen.months.currentData()),
                         ("Daniel", "name"))

    def test_words(self):
        """The Mac has no business in the app for Windows."""
        android(self.phone)
        window = self.window()
        window.start.phone.click()
        self.wait_until("neue Fotos")
        errors = [sources.NotEnoughSpace(10, 5), sources.DestinationGone(),
                  sources.DestinationReadOnly(), sources.DestinationMoved(),
                  self.app.StillInUse(), PermissionError(13, "nein"), OSError("x")]
        drive = self.pretend_drives()
        window.settings["dest"] = str(drive / "Fotos")
        for error in errors:
            window.failed(error)
            self.check_yellow()
        texts = [w.accessibleName() for w in window.findChildren(self.app.QLabel)]
        texts += [w.text() for w in window.findChildren(self.app.QPushButton)]
        texts += [w.accessibleName() for w in window.findChildren(self.app.PrintButton)]
        for text in texts:
            for word in ("Mac", "iPhone", "Mama", "Finder"):
                self.assertNotIn(word, text)

    def test_raw_preview(self):
        from PySide6.QtCore import QBuffer, QByteArray
        from PySide6.QtGui import QColor, QImage
        image = QImage(160, 100, QImage.Format.Format_RGB32)
        image.fill(QColor("#c33"))
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QBuffer.OpenModeFlag.WriteOnly)
        image.save(buffer, "JPEG")
        inside = bytes(data.data())
        table = (struct.pack("<H", 3) + struct.pack("<HHIHxx", 0x0112, 3, 1, 8)
                 + struct.pack("<HHII", 0x0201, 4, 1, 100)
                 + struct.pack("<HHII", 0x0202, 4, 1, len(inside)) + bytes(4))
        raw = make(self.root / "DSC1.ARW", (b"II*\0" + struct.pack("<I", 8) + table)
                   .ljust(100, b"\0") + inside + bytes(500))
        found = self.app.preview(raw)
        self.assertGreater(found.height(), found.width())   # held upright
        self.assertGreater(found.pixelColor(5, 5).red(), 150)
        for broken in (b"II*\0", b"II*\0\xff\xff\xff\xff", b"other", raw.read_bytes()[:60]):
            self.assertIsNone(self.app._raw_preview(make(self.root / "x.arw", broken), 200))


# ---------------------------------------------------------------------------
# From here on it takes a real Windows
# ---------------------------------------------------------------------------

if ON_WINDOWS:
    import system_windows as windows


def powershell(command: str) -> str:
    done = subprocess.run(["powershell", "-NoProfile", "-Command", command],
                          capture_output=True, text=True, timeout=120)
    return (done.stdout + done.stderr).strip()


class Drive:
    """A disk image with a drive letter. Making and connecting one takes an
    administrator, which the user on GitHub's machines is."""

    def __init__(self, test: unittest.TestCase, letter: str, label: str,
                 filesystem: str = "exfat", megabytes: int = 2000):
        self.image = Path(os.path.realpath(test.root), f"{label} {time.monotonic_ns()}.vhdx")
        self.root = Path(f"{letter}:\\")
        test.addCleanup(self.pull)
        self._diskpart(f'create vdisk file="{self.image}" maximum={megabytes} type=expandable')
        self._diskpart(f'select vdisk file="{self.image}"', "attach vdisk")
        self._diskpart(f'select vdisk file="{self.image}"', "create partition primary",
                       f'format fs={filesystem} label="{label}" quick',
                       f"assign letter={letter}")
        self.serial = windows.volume(self.root).serial

    def _diskpart(self, *commands: str) -> str:
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write("\n".join(commands) + "\n")
        try:
            for _ in range(4):                  # now and then it's busy
                done = subprocess.run(["diskpart", "/s", f.name], capture_output=True,
                                      text=True, timeout=120)
                if not done.returncode:
                    return done.stdout
                print(commands, "->", done.stdout[-300:], done.stderr, flush=True)
                time.sleep(2)
        finally:
            os.unlink(f.name)
        raise AssertionError(done.stdout + done.stderr)

    def _image(self, access: int, action) -> int:
        """Windows' own functions for disk images: quicker than any program, and a
        hand on the cable has to be quick."""
        virtdisk = ctypes.WinDLL("virtdisk")
        handle = ctypes.c_void_p()
        code = virtdisk.OpenVirtualDisk(bytes(20), ctypes.c_wchar_p(str(self.image)),
                                        access, 0, None, ctypes.byref(handle))
        if code:
            return code
        try:
            return action(virtdisk, handle)
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)

    def pull(self) -> None:
        """Without ejecting it first."""
        for _ in range(20):
            code = self._image(0x40000, lambda dll, h: dll.DetachVirtualDisk(h, 0, 0))
            if code in (0, 2, 1168):    # done, no such file, wasn't connected
                return
            time.sleep(.1)
        print(f"can't pull {self.image}: {code}", flush=True)

    def plug_in(self, letter: str = "", read_only: bool = False) -> None:
        letter = letter or self.root.drive[0]
        code = self._image(0x10000 if read_only else 0x20000,
                           lambda dll, h: dll.AttachVirtualDisk(
                               h, None, 4 | read_only, 0, None, None))
        if code:
            raise ctypes.WinError(code)
        self.root = Path(f"{letter}:\\")
        end = time.monotonic() + 20
        while time.monotonic() < end:
            now = [d for d in windows.drives() if (v := windows.volume(d)) is not None
                   and v.serial == self.serial]
            if now == [self.root]:
                return
            if now:
                powershell(f"Get-Partition -DriveLetter {now[0].drive[0]} | "
                           f"Set-Partition -NewDriveLetter {letter}")
            time.sleep(.1)
        raise AssertionError(f"{self.image} doesn't show up as {letter}")


@unittest.skipUnless(ON_WINDOWS, "needs Windows")
class TestDrivesOnWindows(TempDirs):

    def setUp(self):
        super().setUp()
        patcher = patch.dict(windows._expected, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_what_windows_says(self):
        system = Path(os.environ["SystemDrive"] + "\\")
        self.assertIn(system, windows.drives())
        self.assertFalse(windows.is_external(system))
        self.assertTrue(windows.is_built_in(system))
        self.assertIsNone(windows.drive_of(Path.home() / "Pictures"))
        self.assertIsNone(windows.drive_of(Path(r"\\server\fotos\2026")))
        drive = Drive(self, "R", "Backup")
        self.assertTrue(windows.is_external(drive.root))
        self.assertFalse(windows.is_built_in(drive.root))
        self.assertEqual(windows.drive_of(drive.root / "Fotos"), drive.root)
        self.assertEqual(windows.name_of(drive.root), "Backup (R:)")
        self.assertEqual(windows.volume(drive.root).format, "exFAT")
        self.assertTrue(windows.is_connected(drive.root))
        self.assertFalse(windows.is_read_only(drive.root))
        drive.pull()
        self.assertFalse(windows.is_connected(drive.root))
        # Where there is no drive now there must have been an external one.
        self.assertEqual(windows.drive_of(drive.root / "Fotos"), drive.root)
        drive.plug_in(read_only=True)
        self.assertTrue(windows.is_read_only(drive.root))

    def test_letters_move(self):
        """The card gets the letter that the backup drive had yesterday."""
        backup = Drive(self, "R", "Backup")
        photos = backup.root / "Fotos"
        photos.mkdir()
        text = windows.remember(photos)
        self.assertRegex(text, r"^[0-9A-F]{8} Backup$")
        backup.pull()
        card = Drive(self, "R", "KARTE")
        (card.root / "DCIM").mkdir()
        windows._expected.clear()               # the app is started again
        windows.expect(photos, text)
        self.assertEqual(windows.drive_of(photos), card.root)
        self.assertFalse(windows.is_connected(card.root))
        self.assertEqual(windows.name_of(card.root), "Backup")
        self.assertIsNone(windows.find_again(photos))
        self.assertEqual(windows.cards(), [card.root])
        backup.plug_in("S")
        self.assertEqual(windows.find_again(photos), Path("S:\\Fotos"))
        self.assertTrue(windows.is_connected(Path("S:\\")))

    def test_eject(self):
        drive = Drive(self, "R", "Backup")
        photo = make(drive.root / "a.jpg", b"x")
        with open(photo, "rb"), self.assertRaises(OSError):
            windows.eject(drive.root)
        self.assertTrue(windows.is_connected(drive.root))
        os.chdir(drive.root)                    # must not be a reason either
        windows.eject(drive.root)
        # A disk image stays until it's detached. Real drives are in test_phone.py.
        drive.pull()
        windows.wait_until_gone(drive.root)
        self.assertFalse(windows.is_connected(drive.root))

    def test_cards(self):
        for folder in ("DCIM/100MSDCF", "PRIVATE/M4ROOT/CLIP", "MP_ROOT", "M4ROOT"):
            with self.subTest(folder):
                drive = Drive(self, "R", "KARTE", "fat32")
                self.assertEqual(windows.cards(), [])
                (drive.root / folder).mkdir(parents=True)
                self.assertEqual(windows.cards(), [drive.root])
                self.assertEqual(windows.cards(not_this=drive.root), [])
                drive.pull()
                drive.image.unlink()

    @patch.object(fb, "DATES_WITHOUT_EXIFTOOL", True)
    def test_formats(self):
        for filesystem in ("exfat", "fat32", "ntfs"):
            with self.subTest(filesystem):
                drive = Drive(self, "R", "Backup", filesystem)
                self.dest = drive.root / "Fotos"
                folder = self.root / f"in {filesystem}"
                names = ["DSC1.ARW", "IMG_2.JPG", "Übung ä.JPG", "a" * 120 + ".JPG"]
                for i, name in enumerate(names):
                    make(folder / name, jpeg(f"2026:07:{i + 1:02d} 10:00:00", name.encode()),
                         datetime(2026, 7, i + 1, 10, 0, 1, 234567))
                source = sources.FolderSource.from_folder(folder)
                with fb.Importer(self.dest, lazy=True, careful=True) as importer:
                    result = sources.transfer(source, source.items(), importer)
                self.assertEqual((result.total, result.failed), (len(names), []))
                before = self.tree()
                drive.pull()
                drive.plug_in()
                self.assertEqual(self.tree(), before)
                with patch.object(fb, "compute_hash", side_effect=AssertionError), \
                        fb.Importer(self.dest, lazy=True) as importer:
                    self.assertEqual(sources.check(source, importer).new, [])
                drive.pull()
                drive.image.unlink()

    @patch.object(fb, "DATES_WITHOUT_EXIFTOOL", True)
    def test_pulling_the_drive_never_loses_a_photo(self):
        """"Verschieben" deletes the original: only once the copy is safe."""
        drive = Drive(self, "R", "Backup")
        for delay in (.05, .2, .4, .8, None):
            self.dest = drive.root / f"Fotos {delay}"
            folder, photos = self.root / f"in {delay}", {}
            for i in range(24):
                path = make(folder / f"IMG_{i}.JPG",
                            jpeg("2026:03:08 10:00:00", os.urandom(4_000_000 + i)))
                photos[path.name] = path.read_bytes()
            source = sources.FolderSource.from_folder(folder, keep_originals=False)
            hand = threading.Timer(delay or 0, drive.pull)
            if delay:
                hand.start()
            with contextlib.suppress(OSError, sources.DestinationGone), \
                    fb.Importer(self.dest, lazy=True, careful=True) as importer:
                sources.transfer(source, source.items(), importer)
            hand.join() if delay else drive.pull()
            drive.plug_in()
            there = {p.name: p.read_bytes() for p in fb.walk_files(self.dest)
                     if p.suffix != ".partial"} if self.dest.is_dir() else {}
            left = {p.name for p in folder.iterdir()}
            print(f"pulled after {delay or 'everything'}: {len(there)} on the drive, "
                  f"{len(left)} originals left", flush=True)
            for name, content in photos.items():
                if name in there:
                    self.assertEqual(there[name], content, name)
                else:
                    self.assertIn(name, left, "lost")


@unittest.skipUnless(ON_WINDOWS, "needs Windows")
class TestWindowsItself(TempDirs):

    def test_folders(self):
        for name in ("Pictures", "Downloads"):
            self.assertTrue(windows.known_folder(name).is_absolute())
        self.assertTrue(windows.may_write(self.root))
        self.assertFalse(windows.may_write(self.root / "gibt es nicht"))

    def test_thumbnail(self):
        pixels, width, height = windows.thumbnail(fb.APP_DIR / "pictures" / "leaf.jpg", 200)
        self.assertEqual(len(pixels), 4 * width * height)
        self.assertGreaterEqual(max(width, height), 200)
        middle = 4 * (width * (height // 2) + 3 * width // 10)
        blue, _green, red = pixels[middle:middle + 3]
        self.assertGreater(blue, red)           # it's a blue print
        self.assertIsNone(windows.thumbnail(make(self.root / "a.xyz", b"?"), 200))

    def test_switches(self):
        self.assertIn(windows.wants_calm(), (True, False))
        windows.keep_awake(True)
        windows.keep_awake(False)

    def test_names_that_windows_does_not_like(self):
        for name, good in {
            "Bild 12:30?.jpg": "Bild 12_30_.jpg", "a<b>|c\"*.jpg": "a_b__c__.jpg",
            "CON.jpg": "_CON.jpg", "Ende. ": "Ende", "IMG_1.jpg": "IMG_1.jpg",
        }.items():
            self.assertEqual(fb.safe_name(name), good)
        with zipfile.ZipFile(self.root / "a.zip", "w") as archive:
            archive.writestr("Fotos/Bild 12:30.jpg", jpeg("2026:12:20 10:00:00"))
        with patch.object(fb, "DATES_WITHOUT_EXIFTOOL", True):
            source = sources.ZipSource(self.root / "a.zip")
            sources.transfer(source, source.items(), self.importer())
            self.assertEqual([Path(n).name for n in self.tree()], ["Bild 12_30.jpg"])
            self.assertEqual(sources.check(source, self.importer()).new, [])

    def test_virus_scanner_looks_at_new_files(self):
        src = make(self.root / "a.jpg", b"x" * 1000)
        target = self.dest / "a.jpg"
        real, hands = os.replace, []

        def scanned(a, b):
            if not hands:
                hands.append(open(a, "rb"))     # without permission to rename
                threading.Timer(.3, hands[0].close).start()
            return real(a, b)
        with patch.object(fb.os, "replace", scanned):
            fb.safe_transfer(src, target, copy=True)
        self.assertEqual(target.stat().st_size, 1000)

    def test_only_one_window(self):
        code = ("import system_windows as windows, sys; first = windows.is_first(); print(first, flush=True);"
                "first and (windows.wait_for_second_start(), print('again', flush=True))")
        first = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                                 text=True, cwd=fb.APP_DIR)
        self.addCleanup(first.stdout.close)
        self.addCleanup(first.kill)
        self.assertEqual(first.stdout.readline().strip(), "True")
        second = subprocess.run([sys.executable, "-c", code], capture_output=True,
                                text=True, cwd=fb.APP_DIR, timeout=30)
        self.assertEqual(second.stdout.strip(), "False")
        self.assertEqual(first.stdout.readline().strip(), "again")

    def test_portable_devices(self):
        """Without a phone there isn't much to see, but everything has to answer."""
        import wpd
        found = wpd.Wpd()
        for kind in ("phone", "camera"):
            print(kind, found.find(kind), flush=True)
        values, keys = wpd.Values(new=True), wpd.Keys(new=True)
        keys.add(wpd.byref(wpd.NAME))
        values.set_text(wpd.byref(wpd.NAME), "Übung")
        values.set_number(wpd.byref(wpd.DEVICE_TYPE), 3)
        self.assertEqual(values.text(wpd.NAME), "Übung")
        self.assertEqual(values.number(wpd.DEVICE_TYPE), 3)
        self.assertEqual((values.text(wpd.FILE_NAME), values.number(wpd.SIZE, wpd.c_uint64),
                          values.guid(wpd.CONTENT_TYPE), values.date(wpd.DATES[0])),
                         ("", 0, b"", None))
        date = wpd.Variant(7, (0, 0, 0), (0,) * 16)
        struct.pack_into("<d", date.value, 0, (WHEN - datetime(1899, 12, 30))
                         / timedelta(days=1))
        values.set_value = wpd._method(5, wpd.POINTER(wpd.Key),
                                       wpd.POINTER(wpd.Variant)).__get__(values)
        values.set_value(wpd.byref(wpd.DATES[0]), wpd.byref(date))
        self.assertEqual(values.date(wpd.DATES[0]), WHEN.timestamp())
        with self.assertRaises(wpd.WpdError):
            found.open(r"\\?\usb#gibt-es-nicht")


@unittest.skipUnless(ON_WINDOWS and PySide6, "needs Windows and PySide6")
class TestWindowOnDrives(WindowTests):
    """The window with a real drive: ejecting, pulling, and moving letters."""

    LOOK = "windows"
    PATIENCE = 300      # disk images take their time

    def setUp(self):
        super().setUp()
        patcher = patch.dict(windows._expected, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("FOLDERBUDDY_FAKE_CARD")     # real ones here
        self.drive = Drive(self, "R", "Backup")
        self.dest = self.drive.root / "Fotos"
        self.app.save_settings({**self.app.defaults(), "dest": str(self.dest)})
        self.photos(self.camera_roll / "DCIM" / "Camera", 30)

    def test_eject_and_come_back_with_another_letter(self):
        window = self.window()
        self.assertIn("Deine Fotos kommen nach: Backup (R:) › Fotos", self.where())
        window.start.phone.click()
        self.wait_until("30 neue Fotos")
        self.press_yellow("Jetzt übertragen")
        text = self.wait_until("30 Fotos sind jetzt auf „Backup (R:)“.")
        self.assertIn("die Festplatte erst nach dem Auswerfen", text)
        self.shot("W8 Fertig auf der Festplatte")
        with open(next(fb.walk_files(self.dest)), "rb"):    # somebody looks at it
            self.press_yellow("Festplatte auswerfen")
            self.wait_until("„Backup (R:)“ wird noch benutzt")
        self.press_yellow("Noch einmal versuchen")
        self.wait_until("Festplatte jetzt abziehen")
        self.drive.pull()
        window.message.other.click()
        self.wait_until("Die Festplatte „Backup“ ist gerade nicht angeschlossen.")
        # A memory card comes first and gets the letter.
        card = Drive(self, "R", "KARTE")
        memory_card(card.root)
        self.wait_for(lambda: window.start.camera.note == "Karte gefunden")
        window.start.camera.click()
        self.wait_until("Die Festplatte „Backup“ fehlt")
        self.shot("W9 Festplatte fehlt")
        self.assertFalse((card.root / "Fotos").exists())
        self.drive.plug_in("S")
        self.wait_until("4 neue Fotos und 1 Video")         # goes on by itself
        self.press_yellow("Jetzt übertragen")
        self.wait_until("4 Fotos und 1 Video sind jetzt auf „Backup (S:)“.")
        self.assertFalse((card.root / "Fotos").exists())
        self.assertEqual(self.app.load_settings()["dest"], "S:\\Fotos")
        window.show_device("phone")
        self.wait_until("Alles schon auf „Backup (S:)“")

    def test_pulled_in_the_middle(self):
        window = self.window("delay=0.1")
        window.start.phone.click()
        self.wait_until("30 neue Fotos")
        self.press_yellow("Jetzt übertragen")
        self.wait_until("Foto 15 von 30")
        self.drive.pull()
        self.wait_until("Die Festplatte „Backup“ fehlt")
        self.drive.plug_in()
        self.wait_until("neue Fotos")
        self.press_yellow("Jetzt übertragen")
        self.wait_until("Fertig!")
        self.assertEqual(len(self.tree()), 30)
        self.assertFalse(list(self.dest.rglob("*.partial")))

    def test_card_is_no_place_for_photos(self):
        card = Drive(self, "T", "KARTE")
        (card.root / "DCIM").mkdir()
        window = self.window()
        self.assertIn("Speicherkarte", self.choose(card.root, window.start.change.click))
        self.assertIn("nur für die Fotos",
                      self.choose(Path(os.environ["SystemDrive"] + "\\"),
                                  window.start.change.click))
        self.assertEqual(window.settings["dest"], str(self.dest))
        self.assertTrue(windows.is_connected(self.drive.root))
        new = Drive(self, "U", "Neu")
        self.assertEqual(self.choose(new.root, window.start.change.click), "")
        self.assertIn("Deine Fotos kommen nach: Neu (U:) › Fotos", self.where())


if __name__ == "__main__":
    unittest.main(verbosity=2)

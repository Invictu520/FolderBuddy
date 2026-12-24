"""
The app with a phone, a memory card and an external drive that are really there, as
far as Windows can tell. Runs in the virtual Windows of try_phone.sh.

ask("plug phone") lets hand.py on the other side put the phone on the cable.
"""

import contextlib
import hashlib
import json
import logging
import os
import re
import socket
import subprocess
import sys
import time
import unittest
from datetime import datetime
from pathlib import Path

if os.name == "nt":
    os.environ["FOLDERBUDDY_SCREENSHOTS"] = r"C:\OEM\screens"
import main as fb  # noqa: E402
import sources  # noqa: E402
import system_windows as windows  # noqa: E402
from test_app import WindowTests, jpeg, make  # noqa: E402
from test_windows import memory_card  # noqa: E402

SHARED = Path(os.environ.get("SHARED", r"\\host.lan\Data"))
PHONE = {Path(name): sha1 for name, sha1 in
         json.loads((SHARED / "phone.json").read_text("utf-8")).items()}


def ask(what: str) -> str:
    """Let the hand do something, and wait until it's done."""
    host, port = (SHARED / "hand.txt").read_text().split()
    for attempt in range(30):
        try:
            hand = socket.create_connection((host, int(port)), timeout=60)
            break
        except OSError:                 # it's still busy with something else
            if attempt == 29:
                raise
            time.sleep(1)
    with hand:
        hand.sendall(what.encode())
        hand.shutdown(socket.SHUT_WR)
        return hand.makefile("r").read()


def powershell(command: str) -> str:
    done = subprocess.run(["powershell", "-NoProfile", "-Command", command],
                          capture_output=True, text=True, timeout=300)
    print(command, "->", (done.stdout + done.stderr).strip(), flush=True)
    return done.stdout.strip()


def new_drive(what: str, label: str) -> Path:
    """Plug it in, and wait until Windows has given it a letter."""
    ask(f"plug {what}")
    end = time.monotonic() + 120
    while time.monotonic() < end:
        for drive in windows.drives():
            if (volume := windows.volume(drive)) and volume.label == label:
                return drive
        time.sleep(.2)
    raise AssertionError(f"{label} doesn't show up: "
                         + powershell("Get-Disk; Get-Volume | Format-Table"))


class RealThings(WindowTests):

    LOOK = "windows"
    PATIENCE = 1800

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        diary = logging.StreamHandler(sys.stdout)
        diary.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))
        cls.app.log.addHandler(diary)
        cls.app.log.setLevel(logging.INFO)
        cls.addClassCleanup(cls.app.log.removeHandler, diary)

    def setUp(self):
        super().setUp()
        for name in ("FOLDERBUDDY_FAKE_PHONE", "FOLDERBUDDY_FAKE_CAMERA",
                     "FOLDERBUDDY_FAKE_CARD"):
            os.environ.pop(name)
        self.addCleanup(lambda: [ask(f"unplug {t}") for t in ("phone", "card", "disk")])

    def wait_until(self, text: str, seconds: float = 120) -> str:
        try:
            self.wait_for(lambda: text in self.where(), seconds)
        except AssertionError:
            ask(f"picture {self.id().split('.')[-1]}")
            raise
        return self.where()

    def shot(self, name: str):
        super().shot(name)
        ask(f"picture {name.split()[0]}")

    def wait_for_photo(self, number: int) -> None:
        """Until at least so many have been transferred."""
        def far_enough() -> bool:
            found = re.match(r"(?:Foto|Video) (\d+) von", self.where())
            return (int(found[1]) if found else 0) >= number
        self.wait_for(far_enough, 120)

    def check(self, wanted: dict[Path, str]) -> None:
        """Has everything arrived, and nothing else?"""
        there = {hashlib.sha1(p.read_bytes()).hexdigest(): p.name
                 for p in fb.walk_files(self.dest)}
        self.assertEqual(there, {sha1: path.name for path, sha1 in wanted.items()})

    def album(self, *folder: str) -> dict[Path, str]:
        return {name: sha1 for name, sha1 in PHONE.items()
                if name.parts[:len(folder)] == folder
                and not any(part.startswith(".") for part in name.parts)}


class TestPhone(RealThings):

    def test_phone(self):
        window = self.window()
        window.start.phone.click()
        self.wait_until("Schließ dein Handy an")
        start = time.monotonic()
        print(ask("plug phone"), flush=True)
        self.wait_until("neue Fotos und 1 Video", 400)      # Windows gets to know it
        print(f"list after {time.monotonic() - start:.1f} s, "
              f"called {window.phone.name!r}", flush=True)
        self.assertIn("61 neue Fotos und 1 Video", self.where())
        albums = [box.property("album") for box in window.message.albums.boxes]
        self.assertEqual(albums, ["Kamera", "Downloads", "Gross", "Screenshots", "Viele",
                                  "WhatsApp"])
        self.shot("P1 Gefunden")
        self.press_yellow("Jetzt übertragen")
        self.wait_until("Fertig!")
        self.shot("P2 Fertig")
        self.check(self.album("DCIM"))
        folders = {p.parent.relative_to(self.dest) for p in fb.walk_files(self.dest)}
        self.assertEqual(folders, {Path("2026", "12_Dezember")})
        # Nothing new the second time, and that has to be quick.
        window.message.other.click()
        window.start.phone.click()
        start = time.monotonic()
        self.wait_until("Alles schon auf dem PC")
        print(f"second look after {time.monotonic() - start:.1f} s", flush=True)
        next(b for b in window.message.albums.boxes
             if b.property("album") == "WhatsApp").click()
        self.wait_until("1 neues Foto und 1 Video")
        ask("unplug phone")
        self.wait_until("Schließ dein Handy an")

    def test_cable_pulled(self):
        self.app.save_choices(albums={"Kamera": False, "Gross": True})
        ask("plug phone")
        window = self.window()
        self.wait_for(lambda: window.start.phone.note == "Ist angeschlossen", 120)
        window.start.phone.click()
        self.wait_until("40 neue Fotos")
        self.press_yellow("Jetzt übertragen")
        for photo in (8, 20):
            self.wait_for_photo(photo)
            time.sleep(.2)
            ask("unplug phone")
            self.wait_until("Das Handy ist nicht mehr verbunden")
            self.press_yellow("Weiter übertragen")
            self.wait_until("Schließ dein Handy an")
            ask("plug phone")
            self.wait_until("hast du schon auf dem PC")
            self.press_yellow("Jetzt übertragen")
        self.wait_until("Fertig!")
        self.check(self.album("Pictures", "Gross"))


    def test_many_photos(self):
        """Small ones, so this is what every photo takes on top of its size."""
        self.app.save_choices(albums={"Kamera": False, "Viele": True})
        ask("plug phone")
        window = self.window()
        self.wait_for(lambda: window.start.phone.note == "Ist angeschlossen", 120)
        start = time.monotonic()
        window.start.phone.click()
        self.wait_until("3.000 neue Fotos", 600)
        print(f"3000 photos listed in {time.monotonic() - start:.1f} s", flush=True)
        self.press_yellow("Jetzt übertragen")
        start = time.monotonic()
        self.wait_until("Fertig!", 900)
        print(f"and copied in {time.monotonic() - start:.1f} s", flush=True)
        self.check(self.album("Pictures", "Viele"))


class TestCardAndDrive(RealThings):

    def test_card_and_drive(self):
        card = new_drive("card", "KARTE")
        memory_card(card)
        self.photos(card / "DCIM" / "101MSDCF", 25)
        for i in range(30):
            make(card / "DCIM" / "102MSDCF" / f"DSC1{i:04}.ARW",
                 jpeg("2026:10:03 10:00:00", os.urandom(8_000_000 + i)),
                 datetime(2026, 10, 3, 10, 0, i))
        disk = new_drive("disk", "Backup")
        print("card", card, windows._connection(card), "disk", disk,
              windows._connection(disk), windows.name_of(disk), flush=True)
        self.assertTrue(windows.is_external(card) and windows.is_external(disk))
        self.assertEqual(windows.cards(), [card])

        window = self.window()
        self.assertEqual(self.choose(disk, window.start.change.click), "")
        self.dest = disk / "Fotos"
        self.assertIn("Deine Fotos kommen nach: Backup (", self.where())
        self.wait_for(lambda: window.start.camera.note == "Karte gefunden")
        window.start.camera.click()
        self.wait_until("59 neue Fotos und 1 Video")
        self.shot("P3 Karte")
        self.press_yellow("Jetzt übertragen")
        self.wait_for_photo(32)         # the small ones are done by then
        ask("unplug card")
        self.wait_until("Die Speicherkarte fehlt")
        self.press_yellow("Weiter übertragen")
        self.wait_until("Karte oder Kamera anschließen")
        ask("plug card")
        self.wait_until("die werden übersprungen")
        self.press_yellow("Jetzt übertragen")
        self.wait_for_photo(2)
        ask("unplug disk")
        self.wait_until("Die Festplatte „Backup“ fehlt")
        # The worst that can happen: the drive comes back with another letter,
        # because the memory card has got the old one. "mountvol /r" lets Windows
        # forget whose it was.
        powershell("mountvol /r")
        powershell(f"Set-Partition -DriveLetter {card.drive[0]} "
                   f"-NewDriveLetter {disk.drive[0]}")
        self.assertEqual(windows.volume(disk).label, "KARTE")
        ask("plug disk")
        self.wait_until("die werden übersprungen")
        self.press_yellow("Jetzt übertragen")
        text = self.wait_until("Fertig!")
        self.assertIn("die Festplatte erst nach dem Auswerfen", text)
        now = Path(window.settings["dest"])
        print("the drive was", disk, "and is", now, flush=True)
        self.assertNotEqual(now.drive, disk.drive)
        self.dest = now
        self.assertEqual(len(self.tree()), 63)
        self.assertFalse(list(now.rglob("*.partial")))
        [card] = windows.cards()
        self.assertEqual(card, disk)
        self.assertFalse((card / "Fotos").exists())
        for path in fb.walk_files(card / "DCIM"):
            copy = next(p for p in fb.walk_files(now) if p.name == path.name)
            self.assertEqual(copy.read_bytes(), path.read_bytes())
        self.shot("P4 Fertig auf der Festplatte")

        # "Hardware sicher entfernen", with an Explorer window open on the drive.
        window.message.other.click()        # "Fotos ansehen"
        os.startfile(now)
        time.sleep(4)
        self.press_yellow("Festplatte auswerfen")
        self.wait_until("Festplatte jetzt abziehen")
        self.shot("P5 Abziehen")
        self.assertFalse(windows.is_connected(Path(now.anchor)))


class TestInstalled(unittest.TestCase):
    """The installer, and the app that comes out of it."""

    def test_virus_scanner(self):
        """Defender sometimes takes apps made with PyInstaller for something bad."""
        scanner = Path(os.environ["ProgramFiles"], "Windows Defender", "MpCmdRun.exe")
        if not scanner.exists():
            self.skipTest("no Defender here")
        for arguments in (["-SignatureUpdate"],
                          ["-Scan", "-ScanType", "3", "-DisableRemediation",
                           "-File", r"C:\OEM\FolderBuddy-Setup.exe"]):
            done = subprocess.run([scanner, *arguments], capture_output=True, text=True,
                                  timeout=900)
            print(arguments[0], done.returncode, done.stdout.strip()[-600:], flush=True)
        self.assertNotEqual(done.returncode, 2, "Defender doesn't like the installer")

    def test_installed_app(self):
        setup = subprocess.run([r"C:\OEM\FolderBuddy-Setup.exe", "/VERYSILENT",
                                "/SUPPRESSMSGBOXES", "/NORESTART", "/TASKS=desktopicon"])
        self.assertEqual(setup.returncode, 0)
        exe = Path(os.environ["LOCALAPPDATA"], "Programs", "FolderBuddy", "FolderBuddy.exe")
        self.addCleanup(lambda: ask("unplug phone"))
        ask("plug phone")
        time.sleep(5)
        check = subprocess.run([exe, "--check"], capture_output=True, timeout=120)
        print(check.stdout.decode("utf-8", "replace"), flush=True)
        self.assertEqual(check.returncode, 0)
        self.assertIn(b"gefunden: ", check.stdout)
        app = subprocess.Popen([exe])
        self.addCleanup(app.kill)
        time.sleep(12)
        ask("picture P6-installed")
        self.assertIsNone(app.poll())


if __name__ == "__main__":
    print(sys.getwindowsversion(), flush=True)
    with contextlib.suppress(OSError):
        sources.log.info("start")
    unittest.main(verbosity=2)

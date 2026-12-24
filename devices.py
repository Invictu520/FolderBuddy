#!/usr/bin/env python3
"""
FolderBuddy — photos straight from a phone or a camera on the cable.

Neither of them shows up as a drive with a path. Apple's ImageCaptureCore can list
and copy an iPhone's photos (devices_mac.py); on Windows, Windows Portable Devices
do the same for phones and cameras of all kinds (devices_windows.py).

* `Device` is what the app uses: it knows whether a phone is there, what is on
  it, and saves single files to a folder.
* `serve()` is the other end. It runs in a small process of its own, talks to the
  operating system and exchanges one JSON object per line with the app. If that
  side hangs or crashes, the window doesn't.

Nothing in here can delete or change anything on a device.

To try the app without a phone, point FOLDERBUDDY_FAKE_PHONE at a folder with
photos: that folder then plays the phone. FOLDERBUDDY_FAKE_CAMERA does the same for
a camera, and FOLDERBUDDY_LOOK=windows shows the Windows app on other systems.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

log = logging.getLogger("folderbuddy")

# There are two versions of the app: one for the Mac, one for Windows.
WINDOWS = os.environ.get("FOLDERBUDDY_LOOK", os.name) in ("nt", "windows")

HELPER_FLAG = "--device-helper"
FAKE_FOLDERS = {"phone": "FOLDERBUDDY_FAKE_PHONE", "camera": "FOLDERBUDDY_FAKE_CAMERA"}
FAKE_PLAN = "FOLDERBUDDY_FAKE_PLAN"

# States of a Device
NONE = "none"            # no phone on the cable
LOCKED = "locked"        # phone is there, but locked or not trusted yet
CONNECTED = "connected"  # phone is there and could be opened
READING = "reading"      # the phone is telling us what's on it
READY = "ready"          # we have the list of photos

# Give up on a file after this many seconds without any sign of life.
STALLED_AFTER = 60


def available(kind: str = "phone") -> bool:
    return (os.name == "nt" or sys.platform == "darwin" and kind == "phone"
            or bool(os.environ.get(FAKE_FOLDERS[kind])))


@dataclass(frozen=True)
class File:
    id: int
    name: str
    size: int
    when: float | None  # capture time as the phone reports it
    album: str = ""     # Android has one per app: "Kamera", "WhatsApp", …


class DeviceGone(Exception):
    """The cable was pulled (or the phone went away for another reason)."""


class SaveFailed(Exception):
    """One file couldn't be copied; the others may still work."""


class DeviceStuck(Exception):
    """The phone is there, but one file after the other fails."""


class SaveCancelled(Exception):
    pass


# ---------------------------------------------------------------------------
# The app's end
# ---------------------------------------------------------------------------

class Device:
    """`on_change()` is called from a background thread whenever state, name,
    percent or files have changed."""

    def __init__(self, on_change: Callable[[], None] = lambda: None,
                 kind: str = "phone"):
        self.on_change = on_change
        self.kind = kind        # "phone" or "camera"
        self.state = NONE
        self.name = ""
        self.percent = 0
        self.icloud_photos = False
        self.files: list[File] = []
        self.albums: list[tuple[str, bool]] = []    # (name, is it in files?)
        self._by_id: dict[int, File] = {}
        self._by_content: dict[tuple, File] = {}
        self._process: subprocess.Popen | None = None
        self._answers: queue.Queue[dict] = queue.Queue()
        self._wanted: dict | None = None    # how the app asked for the photo list
        self._stopping = False

    # ------------------------------------------------------ start and stop

    def start(self) -> None:
        if available(self.kind) and self._process is None and not self._stopping:
            threading.Thread(target=self._run, daemon=True).start()

    def stop(self) -> None:
        """Ends the helper. It also ends by itself when the app is gone."""
        self._stopping = True
        process = self._process
        if process is not None:
            try:
                process.stdin.close()
                process.wait(timeout=2)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                process.kill()

    def open(self, albums: list[str] | None = None) -> None:
        """Ask for the list of photos. Until this is called, the app only
        knows that a phone is there."""
        self._wanted = {"do": "open", "albums": albums}
        if WINDOWS and self.state == READY:
            self.state, self.percent = READING, 0   # a Mac keeps the list up to date
        self._send(self._wanted)

    def command(self) -> list[str]:
        if getattr(sys, "frozen", False):  # packaged: the app is its own helper
            return [sys.executable, HELPER_FLAG, self.kind]
        return [sys.executable, str(Path(__file__).resolve()), HELPER_FLAG, self.kind]

    def _run(self) -> None:
        """Background thread: run the helper, restart it should it crash."""
        for attempt in range(5):
            try:
                self._process = subprocess.Popen(
                    self.command(), stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    text=True, encoding="utf-8", bufsize=1,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except OSError as e:
                log.error("Helfer (%s) startet nicht: %s", self.kind, e)
                return
            if self._wanted:
                self._send(self._wanted)
            for line in self._process.stdout:
                try:
                    self._handle(json.loads(line))
                except (ValueError, KeyError, TypeError) as e:
                    log.warning("Unverständliche Antwort vom Helfer (%s): %s (%r)",
                                self.kind, e, line[:200])
            code = self._process.wait()
            self._process.stdout.close()
            self._handle({"type": "gone"})
            if self._stopping:
                return
            log.warning("Helfer (%s) beendet mit Code %s, starte ihn neu",
                        self.kind, code)
            time.sleep(1 + attempt)

    def _send(self, message: dict) -> None:
        try:
            self._process.stdin.write(json.dumps(message) + "\n")
            self._process.stdin.flush()
        except (AttributeError, OSError, ValueError):
            pass  # helper not up (yet); _run() repeats what matters

    def _handle(self, message: dict) -> None:
        kind = message["type"]
        if kind in ("bytes", "saved", "failed"):
            self._answers.put(message)
            return
        if kind == "log":
            log.info("%s: %s", self.kind, message["text"])
            return
        if kind == "device":
            self.name = message["name"]
            self.state = LOCKED if message["locked"] else CONNECTED
        elif kind == "reading":
            self.state, self.percent = READING, message["percent"]
        elif kind == "ready":
            self.files = [File(*f) for f in message["files"]]
            self._by_id = {f.id: f for f in self.files}
            self._by_content = {(f.name, f.size, f.when): f for f in self.files}
            self.icloud_photos = message["icloud"]
            self.albums = [tuple(a) for a in message.get("albums", ())]
            self.state = READY
        elif kind == "gone":
            if self.state == NONE:
                return
            self.state, self.name, self.percent = NONE, "", 0
            self.files = []
            self._answers.put(message)
        if kind != "reading" or not self.percent:
            log.info("%s: %s %s", self.kind, self.state, self.name)
        self.on_change()

    # ---------------------------------------------------------------- copy

    def save(self, file: File, folder: Path,
             on_bytes: Callable[[int], None] | None = None,
             cancelled: Callable[[], bool] | None = None) -> list[Path]:
        """Copy one file from the phone into an empty folder and wait for it."""
        while self.state in (CONNECTED, READING):  # plugged in again just now
            if cancelled is not None and cancelled():
                raise SaveCancelled
            time.sleep(0.1)
        if self.state == NONE:
            raise DeviceGone
        # The phone may have been listed again since the app got hold of `file`.
        if self._by_id.get(file.id) != file:
            file = self._by_content.get((file.name, file.size, file.when))
            if file is None:
                raise SaveFailed("Die Datei ist nicht mehr da.")
        while not self._answers.empty():  # leftovers of a cancelled copy
            self._answers.get_nowait()
        self._send({"do": "save", "id": file.id, "to": str(folder)})
        received = 0
        last_sign = time.monotonic()
        while True:
            if cancelled is not None and cancelled():
                self._send({"do": "cancel"})
                raise SaveCancelled
            try:
                answer = self._answers.get(timeout=0.2)
            except queue.Empty:
                if time.monotonic() - last_sign > STALLED_AFTER:
                    self._send({"do": "cancel"})
                    raise SaveFailed("Es kommt keine Antwort mehr.")
                continue
            if answer["type"] == "gone":
                raise DeviceGone
            if answer["id"] != file.id:
                continue
            last_sign = time.monotonic()
            if answer["type"] == "failed":
                raise SaveFailed(answer["reason"])
            done = file.size if answer["type"] == "saved" else answer["done"]
            if on_bytes is not None and done > received:
                on_bytes(done - received)
                received = done
            if answer["type"] == "saved":
                saved = [p for p in Path(folder).iterdir() if p.is_file()]
                if not saved:
                    raise SaveFailed("Die Datei ist nicht angekommen.")
                return saved


# ---------------------------------------------------------------------------
# The helper's end
# ---------------------------------------------------------------------------

def serve() -> int:
    """Runs in the helper process until the app closes our stdin."""
    kind = "camera" if "camera" in sys.argv else "phone"
    out = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
    commands: queue.Queue[dict] = queue.Queue()
    news = threading.Event()        # there is a command, no need to go on resting

    def read_commands() -> None:
        with os.fdopen(os.dup(0), "r", encoding="utf-8") as lines:
            for line in lines:
                commands.put(json.loads(line))
                news.set()
        commands.put({"do": "quit"})
        news.set()

    def send(**message) -> None:
        try:
            out.write(json.dumps(message) + "\n")
            out.flush()
        except (BrokenPipeError, ValueError):
            commands.put({"do": "quit"})

    threading.Thread(target=read_commands, daemon=True).start()
    fake = os.environ.get(FAKE_FOLDERS[kind])
    plan = dict(part.split("=", 1) for part in
                os.environ.get(FAKE_PLAN, "").split(",") if "=" in part)
    if WINDOWS:
        import devices_windows
        phone = devices_windows.connect(
            send, kind, devices_windows.FolderDevice(Path(fake), plan) if fake else None,
            rest=news.wait)
    elif fake:
        phone = FakePhone(Path(fake), send, plan)
    else:
        import devices_mac
        phone = devices_mac.connect(send)

    while True:
        phone.wait(0.05)  # does some work, or lets macOS deliver its messages
        news.clear()
        while not commands.empty():
            command = commands.get()
            if command["do"] == "quit":
                phone.close()
                return 0
            if command["do"] == "open":
                phone.open(command["albums"])
            elif command["do"] == "save":
                phone.save(command["id"], command["to"])
            elif command["do"] == "cancel":
                phone.cancel()


class FakePhone:
    """A folder that behaves like an iPhone on the cable, for tests and for
    trying out the app for the Mac. FOLDERBUDDY_FAKE_PLAN can list what happens:

        delay=0.5     seconds between plugging in, unlocking, listing
        unplug=3      pull the cable after three files
        fail=IMG_2    files with this in their name can't be copied
        icloud=1      iCloud Photos is switched on
    """

    def __init__(self, folder: Path, send: Callable[..., None], plan: dict[str, str]):
        self.folder, self.send = folder, send
        self.delay = float(plan.get("delay", 0.5))
        self.unplug = int(plan.get("unplug", 0))
        self.fail = plan.get("fail", "")
        self.icloud = plan.get("icloud") == "1"
        self.paths: list[Path] = []
        self.saved = 0
        self.present = True
        self.steps: list[tuple[float, Callable[[], None]]] = []
        self._later(1, lambda: send(type="device", name="iPhone", locked=True))
        self._later(2, lambda: send(type="device", name="iPhone", locked=False))

    def _later(self, steps: float, action: Callable[[], None]) -> None:
        self.steps.append((time.monotonic() + steps * self.delay, action))

    def wait(self, seconds: float) -> None:
        time.sleep(seconds / 5)
        now = time.monotonic()
        due = [a for t, a in self.steps if t <= now]
        self.steps = [(t, a) for t, a in self.steps if t > now]
        for action in due:
            action()

    def open(self, _albums=None) -> None:
        if self.paths or not self.present:
            return
        self.paths = sorted(p for p in self.folder.rglob("*") if p.is_file())
        for i, percent in enumerate((10, 60, 100)):
            self._later(3 + i, lambda p=percent: self.send(type="reading", percent=p))
        self._later(6, lambda: self.send(
            type="ready", icloud=self.icloud,
            files=[(i, p.name, p.stat().st_size, p.stat().st_mtime)
                   for i, p in enumerate(self.paths)]))

    def save(self, file_id: int, to: str) -> None:
        if self.unplug and self.saved >= self.unplug:
            self.present = False
            self.send(type="gone")
            return
        path = self.paths[file_id]
        if self.fail and self.fail in path.name:
            self.send(type="failed", id=file_id, reason="Testfehler")
            return
        time.sleep(self.delay / 10)
        self.send(type="bytes", id=file_id, done=path.stat().st_size // 2)
        shutil.copyfile(path, Path(to) / path.name)
        self.saved += 1
        self.send(type="saved", id=file_id)

    def cancel(self) -> None:
        pass

    def close(self) -> None:
        pass


if __name__ == "__main__":
    if HELPER_FLAG in sys.argv:
        sys.exit(serve())
    print(__doc__)

#!/usr/bin/env python3
"""
FolderBuddy — photos straight from an iPhone on the cable.

macOS doesn't show an iPhone as a drive. Apple's ImageCaptureCore framework (the
one behind the "Digitale Bilder" app) can list and copy its photos, though.

* `IPhone` is what the app uses: it knows whether a phone is there, what is on
  it, and saves single files to a folder.
* `serve()` is the other end. It runs in a small process of its own, talks to
  ImageCaptureCore (iphone_mac.py) and exchanges one JSON object per line with
  the app. If Apple's side hangs or crashes, the window doesn't.

Nothing in here can delete or change anything on the phone.

To try the app without an iPhone, or on Windows, point FOLDERBUDDY_FAKE_IPHONE
at a folder with photos: that folder then plays the iPhone.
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

HELPER_FLAG = "--iphone-helper"
FAKE_FOLDER = "FOLDERBUDDY_FAKE_IPHONE"

# States of an IPhone
NONE = "none"            # no phone on the cable
LOCKED = "locked"        # phone is there, but locked or not trusted yet
CONNECTED = "connected"  # phone is there and could be opened
READING = "reading"      # the phone is telling us what's on it
READY = "ready"          # we have the list of photos

# Give up on a file after this many seconds without any sign of life.
STALLED_AFTER = 60


def available() -> bool:
    return sys.platform == "darwin" or bool(os.environ.get(FAKE_FOLDER))


@dataclass(frozen=True)
class PhoneFile:
    id: int
    name: str
    size: int
    when: float | None  # capture time as the phone reports it


class PhoneGone(Exception):
    """The cable was pulled (or the phone went away for another reason)."""


class SaveFailed(Exception):
    """One file couldn't be copied; the others may still work."""


class PhoneStuck(Exception):
    """The phone is there, but one file after the other fails."""


class SaveCancelled(Exception):
    pass


# ---------------------------------------------------------------------------
# The app's end
# ---------------------------------------------------------------------------

class IPhone:
    """`on_change()` is called from a background thread whenever state, name,
    percent or files have changed."""

    def __init__(self, on_change: Callable[[], None] = lambda: None):
        self.on_change = on_change
        self.state = NONE
        self.name = ""
        self.percent = 0
        self.icloud_photos = False
        self.files: list[PhoneFile] = []
        self._by_id: dict[int, PhoneFile] = {}
        self._by_content: dict[tuple, PhoneFile] = {}
        self._process: subprocess.Popen | None = None
        self._answers: queue.Queue[dict] = queue.Queue()
        self._wanted = False    # the app asked for the photo list
        self._stopping = False

    # ------------------------------------------------------ start and stop

    def start(self) -> None:
        if available() and self._process is None and not self._stopping:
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

    def open(self) -> None:
        """Ask for the list of photos. Until this is called, the app only
        knows that a phone is there."""
        self._wanted = True
        self._send({"do": "open"})

    @staticmethod
    def _command() -> list[str]:
        if getattr(sys, "frozen", False):  # packaged: the app is its own helper
            return [sys.executable, HELPER_FLAG]
        return [sys.executable, str(Path(__file__).resolve()), HELPER_FLAG]

    def _run(self) -> None:
        """Background thread: run the helper, restart it should it crash."""
        for attempt in range(5):
            try:
                self._process = subprocess.Popen(
                    self._command(), stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    text=True, encoding="utf-8", bufsize=1,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except OSError as e:
                log.error("iPhone-Helfer startet nicht: %s", e)
                return
            if self._wanted:
                self._send({"do": "open"})
            for line in self._process.stdout:
                try:
                    self._handle(json.loads(line))
                except (ValueError, KeyError, TypeError) as e:
                    log.warning("Unverständliche Antwort vom iPhone-Helfer: %s (%r)",
                                e, line[:200])
            code = self._process.wait()
            self._process.stdout.close()
            self._handle({"type": "gone"})
            if self._stopping:
                return
            log.warning("iPhone-Helfer beendet (Code %s), starte ihn neu", code)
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
            log.info("iPhone: %s", message["text"])
            return
        if kind == "device":
            self.name = message["name"] or "iPhone"
            self.state = LOCKED if message["locked"] else CONNECTED
        elif kind == "reading":
            self.state, self.percent = READING, message["percent"]
        elif kind == "ready":
            self.files = [PhoneFile(*f) for f in message["files"]]
            self._by_id = {f.id: f for f in self.files}
            self._by_content = {(f.name, f.size, f.when): f for f in self.files}
            self.icloud_photos = message["icloud"]
            self.state = READY
        elif kind == "gone":
            if self.state == NONE:
                return
            self.state, self.name, self.percent = NONE, "", 0
            self.files = []
            self._answers.put(message)
        log.info("iPhone: %s %s", self.state, self.name)
        self.on_change()

    # ---------------------------------------------------------------- copy

    def save(self, file: PhoneFile, folder: Path,
             on_bytes: Callable[[int], None] | None = None,
             cancelled: Callable[[], bool] | None = None) -> list[Path]:
        """Copy one file from the phone into an empty folder and wait for it."""
        while self.state in (CONNECTED, READING):  # plugged in again just now
            if cancelled is not None and cancelled():
                raise SaveCancelled
            time.sleep(0.1)
        if self.state == NONE:
            raise PhoneGone
        # The phone may have been listed again since the app got hold of `file`.
        if self._by_id.get(file.id) != file:
            file = self._by_content.get((file.name, file.size, file.when))
            if file is None:
                raise SaveFailed("Das Foto ist nicht mehr auf dem iPhone.")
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
                    raise SaveFailed("Das iPhone antwortet nicht mehr.")
                continue
            if answer["type"] == "gone":
                raise PhoneGone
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
    out = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
    commands: queue.Queue[dict] = queue.Queue()

    def read_commands() -> None:
        with os.fdopen(os.dup(0), "r", encoding="utf-8") as lines:
            for line in lines:
                commands.put(json.loads(line))
        commands.put({"do": "quit"})

    def send(**message) -> None:
        try:
            out.write(json.dumps(message) + "\n")
            out.flush()
        except (BrokenPipeError, ValueError):
            commands.put({"do": "quit"})

    threading.Thread(target=read_commands, daemon=True).start()
    fake = os.environ.get(FAKE_FOLDER)
    if fake:
        phone = FakePhone(Path(fake), send)
    else:
        import iphone_mac
        phone = iphone_mac.connect(send)

    while True:
        phone.wait(0.05)  # lets ImageCaptureCore deliver its messages
        while not commands.empty():
            command = commands.get()
            if command["do"] == "quit":
                phone.close()
                return 0
            if command["do"] == "open":
                phone.open()
            elif command["do"] == "save":
                phone.save(command["id"], command["to"])
            elif command["do"] == "cancel":
                phone.cancel()


class FakePhone:
    """A folder that behaves like an iPhone on the cable, for tests and for
    trying out the app. FOLDERBUDDY_FAKE_IPHONE_PLAN can list what happens:

        delay=0.5     seconds between plugging in, unlocking, listing
        unplug=3      pull the cable after three files
        fail=IMG_2    files with this in their name can't be copied
        icloud=1      iCloud Photos is switched on
    """

    def __init__(self, folder: Path, send: Callable[..., None]):
        self.folder, self.send = folder, send
        plan = dict(part.split("=", 1) for part in
                    os.environ.get("FOLDERBUDDY_FAKE_IPHONE_PLAN", "").split(",")
                    if "=" in part)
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

    def open(self) -> None:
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

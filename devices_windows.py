"""
FolderBuddy — phones and cameras on the cable, on Windows.

Runs in the helper process started by devices.py. Looks once a second what is
plugged in, lists the photos and copies them, always in small steps so that
"Abbrechen" gets through at any time. The conversation with Windows itself is in
wpd.py; `FolderDevice` stands in for it where there is no phone.

Android keeps photos in one folder per app, and so does every gallery on the phone:
there they are called albums. Reading all of them takes long, and hardly anybody
wants every picture from WhatsApp among their photos. So only the camera's own
album is read at first; the app offers the others.
"""

from __future__ import annotations

import contextlib
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Callable, Generator

from main import safe_name

LOOK_SECONDS = 1.0      # between two looks at what is plugged in
STEP_SECONDS = 0.1      # work this long before listening to the app again
CAMERA = "Kamera"       # the album that is read if the app doesn't say otherwise

# DCIM/Camera, or DCIM/100ANDRO and the like, as on digital cameras
_CAMERA_FOLDER = re.compile(r"camera|opencamera|\d{3}[a-z0-9_]{5}", re.I)
_WHATSAPP = (("android", "media", "com.whatsapp", "whatsapp", "media"),
             ("android", "media", "com.whatsapp.w4b", "whatsapp business", "media"),
             ("whatsapp", "media"))
# Sony: small pictures for the camera's own display, small copies of videos
_CAMERA_JUNK = ("thmbnl", "sub")
# ILCE-7M4, DSC-RX100M7, ZV-E10 … The phones are called XQ-BC52, SO-51B or Xperia.
_SONY_CAMERA = re.compile(r"ilc|ilm|ilx|dsc|dslr|slt|nex|zv|hdr|fdr|pxw", re.I)


@dataclass(frozen=True)
class Entry:
    """A file or folder on the device."""
    id: str
    name: str
    is_folder: bool
    size: int = 0
    when: float | None = None
    hidden: bool = False


@dataclass
class Album:
    name: str
    folders: list[str] = field(default_factory=list)
    files: list[Entry] = field(default_factory=list)     # not in a folder


@dataclass
class Copy:
    id: int
    entry: Entry
    reader: object
    out: BinaryIO
    done: int = 0


def kind_of(number: int, maker: str, model: str, folders: Callable[[], set[str]]
            ) -> str | None:
    """Is this a "phone" or a "camera"? `number` is what the device says about
    itself. Many leave that out; then its name and its folders have to tell. None if
    there is nothing to see yet, which means a phone that is locked."""
    if "apple" in maker.lower():
        return "phone"                      # iPhones claim to be a camera
    if number in (1, 4):                    # 4 is a video camera
        return "camera"
    if number == 3:
        return "phone"
    if "sony" in maker.lower() and _SONY_CAMERA.match(model):
        return "camera"
    names = folders()
    if not names:
        return None
    return "camera" if "dcim" in names and "android" not in names else "phone"


def connect(send, kind: str, devices=None, rest=time.sleep) -> "Watcher":
    """Look for phones or cameras. `send(type=..., ...)` reports to the app, and
    `rest(seconds)` waits until there is something to do."""
    if devices is None:
        import wpd
        devices = wpd.Wpd()
    return Watcher(send, kind, devices, rest)


class Watcher:

    def __init__(self, send, kind: str, devices, rest=time.sleep):
        self.send, self.kind, self.devices, self.rest = send, kind, devices, rest
        self.wanted = False                     # the app asked for the photos
        self.albums: list[str] | None = None    # … from these albums
        self.look_at = 0.0
        self.numbers: dict[tuple, int] = {}     # never used twice
        self.last_words = ""
        self._forget()

    def _forget(self) -> None:
        self.device: str | None = None
        self.name = ""
        self.connection = None
        self.storages: list[str] = []           # none while the phone is locked
        self.known: dict[str, Entry] = {}       # what we have asked for already
        self.files: dict[int, Entry] = {}
        self.listing: Generator | None = None
        self.percent = -1
        self.copying: Copy | None = None
        self.waiting: list[tuple[int, str]] = []

    # ------------------------------------------- called by devices.serve()

    def wait(self, seconds: float) -> None:
        """Do a small piece of whatever there is to do."""
        if self.copying is None and self.waiting:
            self._start_copy()
        if self.copying is not None:
            self._copy_on()
            return
        if time.monotonic() >= self.look_at:
            self._look()
        if self.listing is not None:
            self._list_on()
        else:
            self.rest(seconds)

    def open(self, albums: list[str] | None = None) -> None:
        self.wanted, self.albums = True, albums
        if self.storages:
            self._start_list()

    def save(self, file_id: int, folder: str) -> None:
        self.waiting.append((file_id, folder))

    def cancel(self) -> None:
        self.waiting.clear()
        with contextlib.suppress(OSError):
            self._end_copy()

    def close(self) -> None:
        self.cancel()
        if self.connection is not None:
            self.connection.close()

    # ------------------------------------------------- what is plugged in?

    def _log(self, text: str) -> None:
        if text != self.last_words:             # not the same every second
            self.last_words = text
            self.send(type="log", text=text)

    def _present(self) -> dict[str, str]:
        try:
            return self.devices.find(self.kind)
        except OSError as e:
            self._log(f"Kann nicht nachsehen: {e}")
            return {}

    def _look(self) -> None:
        self.look_at = time.monotonic() + LOOK_SECONDS
        present = self._present()
        if self.device is not None and self.device not in present:
            self._gone()
        if self.device is None:
            if not present:
                return
            self.device, self.name = next(iter(present.items()))
            self._log(f"gefunden: {self.name}")
            self._connect()
            self.send(type="device", name=self.name, locked=not self.storages)
        elif not self.storages:
            self._connect()
            if not self.storages:
                return
            self.send(type="device", name=self.name, locked=False)
        else:
            return
        if self.storages and self.wanted:
            self._start_list()

    def _gone(self) -> None:
        self.cancel()
        self._forget()
        self.send(type="gone")

    def _is_gone(self) -> bool:
        """After something has failed. Windows needs a moment to notice that the
        cable was pulled."""
        for _ in range(8):
            if self.device not in self._present():
                return True
            time.sleep(.25)
        return False

    def _connect(self) -> None:
        """Phones that are locked, or only charging, can be opened, but don't show
        any memory. So keep trying."""
        try:
            if self.connection is not None:
                self.connection.close()
                self.connection = None
            connection = self.devices.open(self.device)
            self.storages = connection.storages()
            self.connection = connection
        except OSError as e:
            self.storages = []
            self._log(f"{self.name} lässt sich noch nicht öffnen: {e}")

    # ------------------------------------------------------ the photo list

    def _start_list(self) -> None:
        self.listing = self._list()
        self.percent = 0
        self.send(type="reading", percent=0)

    def _list_on(self) -> None:
        end = time.monotonic() + STEP_SECONDS
        try:
            for percent in self.listing:
                if time.monotonic() > end:
                    if percent != self.percent:
                        self.percent = percent
                        self.send(type="reading", percent=percent)
                    return
            self.listing = None
        except OSError as e:
            self._log(f"Liste abgebrochen: {e}")
            self.listing = None
            if self._is_gone():
                self._gone()
            else:
                self.storages = []              # _look() opens it again

    def _list(self) -> Generator[int, None, None]:
        """Read the list of photos. Gives the progress in percent."""
        self.done = self.total = self.unreadable = 0
        yield 0
        albums = None if self.kind == "camera" else (yield from self._find_albums())
        chosen: list[tuple[str, list[Entry]]] = []
        offered: list[tuple[str, bool]] = []
        if albums is None:
            chosen.append(("", (yield from self._files(self.storages))))
        else:
            names = [a.name for a in albums]
            wanted = ([n for n in names if n in (self.albums or ())]
                      or [n for n in names if n == CAMERA] or names)
            for album in albums:
                offered.append((album.name, album.name in wanted))
                if album.name in wanted:
                    skip = ("sent",) if album.name == "WhatsApp" else ()
                    files = album.files + (yield from self._files(album.folders, skip))
                    chosen.append((album.name, files))
        self.files, rows, empty = {}, [], 0
        for album, entries in chosen:
            for entry in entries:
                if not entry.size:              # nothing to copy
                    empty += 1
                    continue
                number = self.numbers.setdefault((self.device, entry), len(self.numbers))
                self.files[number] = entry
                rows.append((number, safe_name(entry.name), entry.size, entry.when, album))
        self._log(f"{len(rows)} Dateien, {empty} ohne Inhalt, "
                  f"{self.unreadable} nicht lesbar, Alben: "
                  + (", ".join(name for name, _ in offered) or "keine"))
        self.send(type="ready", files=rows, icloud=False, albums=offered)

    def _entries(self, folders: list[str]) -> Generator[int, None, list[Entry]]:
        """What is in these folders, without the ones below."""
        # The bare list is quick, and says how much there is to ask for.
        ids = [i for folder in folders for i in self.connection.children(folder)]
        self.total += len(ids)
        found = []
        for i in ids:
            entry = self.known.get(i)
            if entry is None:
                try:
                    entry = self.known[i] = self.connection.entry(i)
                except OSError as e:            # deleted just now?
                    self.unreadable += 1
                    if self.unreadable > 20 or self._is_gone():
                        raise
                    self._log(f"Ein Eintrag ist nicht lesbar: {e}")
            self.done += 1
            if entry is not None and not entry.hidden and not entry.name.startswith("."):
                found.append(entry)
            yield 100 * self.done // self.total
        return found

    def _files(self, folders: list[str], skip: tuple[str, ...] = _CAMERA_JUNK
               ) -> Generator[int, None, list[Entry]]:
        """All files in these folders and in the ones below."""
        files: list[Entry] = []
        while folders:
            entries = yield from self._entries(folders)
            files += [e for e in entries if not e.is_folder]
            folders = [e.id for e in entries if e.is_folder and e.name.lower() not in skip]
        return files

    def _find_albums(self) -> Generator[int, None, list[Album] | None]:
        """The albums of an Android phone, the camera's first. None if this phone
        isn't organised like that (iPhones)."""
        albums: dict[str, Album] = {}

        def album(name: str) -> Album:
            return albums.setdefault(name.lower(), Album(name))

        def folders_in(folder: str) -> Generator[int, None, dict[str, str]]:
            entries = yield from self._entries([folder])
            return {e.name.lower(): e.id for e in entries if e.is_folder}

        android = False
        for storage in self.storages:           # also a memory card in the phone
            top = yield from folders_in(storage)
            android = android or "dcim" in top or "android" in top
            for folder, loose in (("dcim", CAMERA), ("pictures", "Bilder"),
                                  ("movies", "Filme")):
                if folder not in top:
                    continue
                for entry in (yield from self._entries([top[folder]])):
                    if not entry.is_folder:
                        album(loose).files.append(entry)
                    elif folder == "dcim" and _CAMERA_FOLDER.fullmatch(entry.name):
                        album(CAMERA).folders.append(entry.id)
                    else:
                        album(entry.name).folders.append(entry.id)
            if "download" in top:
                album("Downloads").folders.append(top["download"])
            for path in _WHATSAPP:
                inside = top
                for name in path[:-1]:
                    inside = (yield from folders_in(inside[name])) if name in inside else {}
                if path[-1] in inside:
                    media = yield from folders_in(inside[path[-1]])
                    for name, folder in media.items():
                        if name.endswith((" images", " video")):
                            album("WhatsApp").folders.append(folder)
        if not android:
            return None
        return sorted((a for a in albums.values() if a.files
                       or any(self.connection.children(f) for f in a.folders)),
                      key=lambda a: (a.name != CAMERA, a.name.lower()))

    # ---------------------------------------------------------------- copy

    def _end_copy(self) -> None:
        if self.copying is not None:
            copy, self.copying = self.copying, None
            copy.out.close()                    # can fail if the disk is full

    def _start_copy(self) -> None:
        file_id, folder = self.waiting.pop(0)
        entry = self.files.get(file_id)
        if entry is None or self.connection is None:
            self.send(type="failed", id=file_id, reason="Datei nicht mehr da")
            return
        try:
            reader = self.connection.read(entry.id)
        except OSError as e:
            self._copy_failed(file_id, e)
            return
        try:
            out = open(Path(folder, safe_name(entry.name)), "wb")
        except OSError as e:
            self.send(type="failed", id=file_id, reason=str(e))
            return
        self.copying = Copy(file_id, entry, reader, out)

    def _copy_on(self) -> None:
        copy = self.copying
        end = time.monotonic() + STEP_SECONDS
        try:
            while time.monotonic() < end:
                piece = copy.reader.read()
                if piece:
                    copy.out.write(piece)
                    copy.done += len(piece)
                    continue
                self._end_copy()
                # 4 GB minus one byte is how older phones say "even bigger".
                if copy.done < copy.entry.size != 0xFFFFFFFF:
                    raise OSError(f"nach {copy.done} von {copy.entry.size} Bytes zu Ende")
                self.send(type="saved", id=copy.id)
                return
        except OSError as e:
            with contextlib.suppress(OSError):
                self._end_copy()
            self._copy_failed(copy.id, e)
            return
        self.send(type="bytes", id=copy.id, done=copy.done)

    def _copy_failed(self, file_id: int, error: OSError) -> None:
        self._log(f"Kopieren abgebrochen: {error}")
        if self._is_gone():
            self._gone()
            return
        self._connect()                         # a fresh start for the next one
        self.send(type="failed", id=file_id, reason=str(error))


# ---------------------------------------------------------------------------
# For tests, and to try the app without a phone
# ---------------------------------------------------------------------------

class FolderDevice:
    """A folder that behaves like a phone or camera on the cable, with DCIM,
    Pictures and so on in it. Taking the folder away pulls the cable, and a file
    named ".locked" in it locks the phone. Besides, `plan` can say:

        delay=0.5     seconds for every file
        fail=IMG_2    files with this in their name can't be copied
    """

    def __init__(self, folder: Path, plan: dict[str, str]):
        self.folder = folder
        self.delay = float(plan.get("delay", 0))
        self.broken = plan.get("fail", "")

    def find(self, kind: str) -> dict[str, str]:
        return {"0": "Handy" if kind == "phone" else CAMERA} if self.folder.is_dir() else {}

    def open(self, _device: str) -> "FolderDevice":
        return self

    def close(self) -> None:
        pass

    def storages(self) -> list[str]:
        return [] if (self.folder / ".locked").exists() else [str(self.folder)]

    def children(self, item: str) -> list[str]:
        return [entry.path for entry in sorted(os.scandir(item), key=lambda e: e.name)]

    def entry(self, item: str) -> Entry:
        stat = os.stat(item)
        return Entry(item, os.path.basename(item), os.path.isdir(item), stat.st_size,
                     stat.st_mtime)

    def read(self, item: str) -> "_SlowFile":
        if self.broken and self.broken in os.path.basename(item):
            raise OSError("Testfehler")
        return _SlowFile(Path(item), self.delay)


class _SlowFile:
    def __init__(self, path: Path, delay: float):
        size = path.stat().st_size
        self.path, self.position, self.piece = path, 0, max(1, size // 2)
        self.delay = delay / 3

    def read(self) -> bytes:
        time.sleep(self.delay)
        with open(self.path, "rb") as f:        # fails once the "cable" is pulled
            f.seek(self.position)
            piece = f.read(self.piece)
        self.position += len(piece)
        return piece

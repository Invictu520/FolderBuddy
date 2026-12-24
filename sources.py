"""
FolderBuddy — where new photos come from: a phone or camera on the cable, a memory
card, a folder, or a ZIP file.

They all look the same to the app. A source lists its photos (`items`) and hands
them over one by one (`fetch`). `check()` compares that list with what is
already in the destination, `transfer()` brings over the rest in small batches,
so a pulled cable or a full disk never costs more than the current photo.

No window code in here; app.py does that.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
import time
import unicodedata
import zipfile
import zlib
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from itertools import islice
from pathlib import Path
from typing import Callable, Iterable

import devices
import main as fb

log = logging.getLogger("folderbuddy")

VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".hevc", ".webm", ".3gp",
                    ".wmv", ".m4v", ".mts", ".m2ts"}
RAW_EXTENSIONS = {".cr2", ".cr3", ".nef", ".arw", ".dng", ".rw2", ".orf", ".raf"}

# A batch is sorted into the destination as soon as it has this many files or
# bytes.
BATCH_FILES = 12
BATCH_BYTES = 300_000_000
SPARE_BYTES = 500_000_000   # never fill the disk completely


class NotEnoughSpace(Exception):
    def __init__(self, needed: int, free: int):
        super().__init__(f"needed {needed}, free {free}")
        self.needed, self.free = needed, free


class DestinationGone(Exception):
    """The destination drive isn't there (any more)."""


class DestinationReadOnly(Exception):
    """The destination drive can only be read, e.g. because it uses NTFS."""


class DestinationMoved(Exception):
    """The folder with all the photos has been in use but isn't there now."""


class BadSource(Exception):
    """Nothing we can use, e.g. a damaged ZIP file. The text is for the user."""


def is_media(name: str) -> bool:
    base = os.path.basename(name)
    return (not base.startswith(".")
            and os.path.splitext(base)[1].lower() in fb.SUPPORTED_EXTENSIONS)


def is_video(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in VIDEO_EXTENSIONS


def is_raw(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in RAW_EXTENSIONS


def is_too_much(folder: Path) -> bool:
    """The home folder or the whole disk: they are full of icons and other
    pictures that nobody wants among their photos."""
    folder, home = folder.resolve(), Path.home().resolve()
    if folder == home or folder in home.parents:
        return True
    if os.name == "nt":
        import system_windows as windows
        if folder == folder.parent:
            return windows.is_built_in(folder)
        system = {os.environ.get(name) for name in (
            "SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData")}
        return (home / "AppData" in (folder, folder.parent)
                or any(s and Path(s) in (folder, *folder.parents) for s in system))
    return (folder == home / "Library"
            or str(folder) in ("/Applications", "/Library", "/System", "/Volumes"))


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Item:
    name: str
    size: int
    ref: object                     # Path, ZipInfo or File
    mtime: float | None = None      # file date the copy will have
    taken: float | None = None      # capture time (only the phone knows it)


class FolderSource:
    """Photos that are ordinary files on this computer."""

    is_device = False       # does it take a cable and devices.py?
    kind = ""               # "phone" or "camera"

    def __init__(self, paths: list[Path], title: str, keep_originals: bool = True):
        self.paths = paths
        self.title = title
        self.keep_originals = keep_originals

    @classmethod
    def from_folder(cls, folder: Path, limit: int | None = None,
                    cancelled: Callable[[], bool] | None = None, **kwargs
                    ) -> "FolderSource":
        if folder.suffix.lower() == ".photoslibrary":
            raise BadSource("Das ist die Mediathek der App „Fotos“. Exportiere die "
                            "Fotos dort in einen Ordner und such dann diesen aus.")
        if folder.suffix.lower() in fb.SKIPPED_FOLDERS:
            raise BadSource("Das ist kein Ordner mit Fotos.")
        if is_too_much(folder):
            raise BadSource("In diesem Ordner liegt fast alles, was auf dem Computer "
                            "ist. Such dir einen aus, in dem nur Fotos liegen.")
        # os.walk() would keep quiet about a folder that we may not open.
        next(folder.iterdir(), None)

        def photos():
            for path in fb.walk_files(folder):
                if cancelled is not None and cancelled():
                    raise fb.Cancelled
                if is_media(path.name):
                    yield path
        return cls(list(islice(photos(), limit)), folder.name, **kwargs)

    def items(self) -> list[Item]:
        result = []
        for path in self.paths:
            try:
                stat = path.stat()
            except OSError as e:
                log.warning("Kann %s nicht lesen: %s", path, e)
                continue
            if stat.st_size:  # Firefox puts an empty file there while it loads
                result.append(Item(path.name, stat.st_size, path, stat.st_mtime))
        return result

    def is_gone(self) -> bool:
        return False


# What a camera puts next to its photos, for itself
_CARD_NOISE = {".thm", ".lrv", ".xmp", ".xml", ".ctg", ".dat", ".db", ".ini", ".txt"}


class CardSource(FolderSource):
    """The memory card of a camera, in a card reader or still in the camera.

    What is on it stays there. The camera keeps lists of its files and gets
    confused when some of them are missing; its own menu is the place to empty it.
    """

    kind = "camera"

    def __init__(self, cards: list[Path], paths: list[Path], others: list[str]):
        super().__init__(paths, "Kamera")
        self.cards, self.others = cards, others

    @classmethod
    def from_cards(cls, cards: list[Path],
                   cancelled: Callable[[], bool] = lambda: False) -> "CardSource":
        paths, others = [], []
        for card in cards:
            for name in ("DCIM", "MP_ROOT", "PRIVATE", "M4ROOT"):
                for path in fb.walk_files(card / name):
                    if cancelled():
                        raise fb.Cancelled
                    if is_media(path.name):
                        paths.append(path)
                    elif name == "DCIM" and path.suffix.lower() not in _CARD_NOISE:
                        others.append(path.name)
        return cls(cards, paths, others)

    def unknown(self) -> list[str]:
        """Files that stay on the card because we don't know their type."""
        return self.others

    def is_gone(self) -> bool:
        return not all(os.path.isdir(card) for card in self.cards)


class ZipSource:
    """A download from iCloud or Google that is still zipped."""

    is_device = False
    kind = ""

    def __init__(self, path: Path):
        self.path = path
        self.title = path.stem

    def items(self) -> list[Item]:
        try:
            with zipfile.ZipFile(self.path) as archive:
                return [Item(fb.safe_name(os.path.basename(info.filename)),
                             info.file_size, info, self._mtime(info))
                        for info in archive.infolist()
                        if not info.is_dir() and info.file_size
                        and is_media(info.filename)
                        and not info.filename.startswith("__MACOSX/")]
        except (zipfile.BadZipFile, OSError, NotImplementedError) as e:
            log.warning("ZIP-Datei %s nicht lesbar: %s", self.path, e)
            raise BadSource("Diese ZIP-Datei ist beschädigt. "
                            "Lade sie am besten noch einmal herunter.") from e

    @staticmethod
    def _mtime(info: zipfile.ZipInfo) -> float | None:
        if info.date_time[0] <= 1980:  # 1980 means "no date" in a ZIP file
            return None
        try:
            return datetime(*info.date_time).timestamp()
        except (ValueError, OverflowError, OSError):
            return None

    def fetch(self, item: Item, folder: Path,
              on_bytes: Callable[[int], None] | None = None,
              cancelled: Callable[[], bool] | None = None) -> list[Path]:
        info: zipfile.ZipInfo = item.ref
        target = folder / item.name
        try:
            with zipfile.ZipFile(self.path) as archive, \
                    archive.open(info) as packed, open(target, "wb") as out:
                while chunk := packed.read(fb.HASH_BLOCK_SIZE):
                    if cancelled is not None and cancelled():
                        raise fb.Cancelled
                    out.write(chunk)
                    if on_bytes is not None:
                        on_bytes(len(chunk))
        except RuntimeError as e:  # zipfile's way of saying "needs a password"
            raise BadSource("Diese ZIP-Datei ist mit einem Passwort geschützt.") from e
        except (zipfile.BadZipFile, zlib.error, EOFError) as e:
            raise devices.SaveFailed(f"in der ZIP-Datei beschädigt ({e})") from e
        if item.mtime is not None:
            os.utime(target, (item.mtime, item.mtime))
        return [target]


class DeviceSource:
    """A phone or camera on the cable."""

    is_device = True

    def __init__(self, device: devices.Device):
        self.device = device
        self.kind = device.kind
        self.title = device.name
        self.failed_in_a_row = 0

    def items(self) -> list[Item]:
        return [Item(f.name, f.size, f, f.when, f.when)
                for f in self.device.files if is_media(f.name)]

    def unknown(self) -> list[str]:
        """Files that stay on the phone because we don't know their type.

        Without the .AAE files: they only say how a photo was edited, and the
        edited photo itself is on the phone as well.
        """
        noise = {".aae", ".plist"} | _CARD_NOISE
        return [f.name for f in self.device.files if not is_media(f.name)
                and os.path.splitext(f.name)[1].lower() not in noise]

    def fetch(self, item: Item, folder: Path,
              on_bytes: Callable[[int], None] | None = None,
              cancelled: Callable[[], bool] | None = None) -> list[Path]:
        attempts = 0
        while True:
            try:
                saved = self.device.save(item.ref, folder, on_bytes, cancelled)
                break
            except devices.SaveCancelled:
                raise fb.Cancelled from None
            except devices.SaveFailed as e:
                log.warning("%s: %s", item.name, e)
                if self.device.state == devices.LOCKED:
                    self._wait_until_unlocked(cancelled)
                    continue
                attempts += 1
                if attempts < 2:
                    time.sleep(1)
                    continue
                self.failed_in_a_row += 1
                if self.failed_in_a_row == 3:
                    self.failed_in_a_row = 0
                    raise devices.DeviceStuck from e
                raise
        self.failed_in_a_row = 0
        if item.taken:  # for the few files without a capture date inside
            for path in saved:
                os.utime(path, (item.taken, item.taken))
        return [p for p in saved if is_media(p.name)]

    def _wait_until_unlocked(self, cancelled: Callable[[], bool] | None) -> None:
        while self.device.state == devices.LOCKED:
            if cancelled is not None and cancelled():
                raise fb.Cancelled
            time.sleep(0.2)


Source = FolderSource | CardSource | ZipSource | DeviceSource


# ---------------------------------------------------------------------------
# What is new?
# ---------------------------------------------------------------------------

@dataclass
class Check:
    new: list[Item] = field(default_factory=list)
    old: list[Item] = field(default_factory=list)   # already there

    def __post_init__(self) -> None:
        self.photos, self.videos = count_media(self.new)
        self.known = sum(count_media(self.old))     # photos, not files
        self.bytes = sum(i.size for i in self.new)

    @property
    def total(self) -> int:
        return self.photos + self.videos

    def only(self, albums: set[str]) -> "Check":
        """The same, but just for these albums of a phone."""
        return Check(*([i for i in items if i.ref.album in albums]
                       for items in (self.new, self.old)))


def count_media(items: list[Item]) -> tuple[int, int]:
    """(photos, videos) as a person would count them.

    A Live Photo is a photo plus a three-second video of the same name; that
    is one photo. So is a raw file with the JPEG that the camera made of it.
    """
    photos: dict[str, list[Item]] = defaultdict(list)
    for item in items:
        if not is_video(item.name):
            photos[os.path.splitext(item.name)[0].lower()].append(item)

    def is_live_photo(video: Item) -> bool:
        stem, ext = os.path.splitext(video.name)
        if ext.lower() != ".mov":
            return False
        return any(video.taken is None or photo.taken is None
                   or abs(video.taken - photo.taken) < 10
                   for photo in photos.get(stem.lower(), []))

    def pictures(same_name: list[Item]) -> int:
        raw = sum(is_raw(i.name) for i in same_name)
        return max(raw, len(same_name) - raw)

    videos = [i for i in items if is_video(i.name) and not is_live_photo(i)]
    return sum(map(pictures, photos.values())), len(videos)


def _crc32(path: Path) -> int | None:
    crc = 0
    try:
        with open(path, "rb") as f:
            while chunk := f.read(fb.HASH_BLOCK_SIZE):
                crc = zlib.crc32(chunk, crc)
    except OSError:
        return None
    return crc


def _same_ends(a: Path, b: Path, length: int = 1 << 16) -> bool:
    """The first and last 64 KB: date, exposure, and the end of the picture."""
    try:
        with open(a, "rb") as one, open(b, "rb") as other:
            if one.read(length) != other.read(length):
                return False
            for file in (one, other):
                file.seek(max(0, file.seek(0, os.SEEK_END) - length))
            return one.read() == other.read()
    except OSError:
        return False


def check(source: Source, importer: fb.Importer,
          cancelled: Callable[[], bool] | None = None,
          doubles: Iterable[tuple[str, int]] = ()) -> Check:
    """Which photos of this source aren't in the destination yet?

    Name and size alone don't prove it's the same photo: cameras reuse names
    after 9999 pictures and some pad all files to the same few sizes. So the
    file date has to match as well; if it doesn't, the contents decide. Files on
    a phone have no padding, there name and size are enough, and nothing has to
    come over the cable just to be compared.

    Memory cards store dates without saying whether it was summer time. After the
    clocks have changed, Windows takes all of them to be an hour off.

    `doubles` are the names and sizes of files on a phone that were brought over
    once and turned out to be there under another name. Only their contents tell,
    so without that note they would be announced as new forever.
    """
    def plain(name: str) -> str:
        # Some drives return "ä" as "a" plus two dots.
        return unicodedata.normalize("NFC", name).lower()

    there: dict[tuple[str, int], list[str]] = defaultdict(list)
    for rel, entry in importer.cache.entries.items():
        name = plain(os.path.basename(rel))
        there[name, entry.size].append(rel)
        # IMG_0001_1.HEIC may be an IMG_0001.HEIC that got a new name because
        # another one was there already.
        original = re.sub(r"_\d+(?=\.[^.]+$)", "", name)
        if original != name:
            there[original, entry.size].append(rel)

    sizes = {entry.size for entry in importer.cache.entries.values()}
    doubles = {(name, size) for name, size in doubles if size in sizes}

    def is_there(item: Item) -> bool:
        candidates = there.get((plain(item.name), item.size), [])
        if source.kind == "phone":
            return bool(candidates) or (item.name, item.size) in doubles
        for rel in candidates if item.mtime is not None else ():
            hours, rest = divmod(abs(importer.cache.entries[rel].mtime - item.mtime)
                                 + 3, 3600)
            if rest < 6 and (hours == 0 or hours == 1 and (
                    source.is_device
                    or isinstance(item.ref, Path)
                    and _same_ends(importer.dest / rel, item.ref))):
                return True
        # The checksum is in the ZIP's table of contents: no need to unpack.
        return isinstance(item.ref, zipfile.ZipInfo) and any(
            _crc32(importer.dest / rel) == item.ref.CRC for rel in candidates)

    new, known = [], []
    listed = set()                                         # for ZIP and phone
    by_size: dict[int, list[Path | str]] = defaultdict(list)  # for local files
    for item in source.items():
        if cancelled is not None and cancelled():
            raise fb.Cancelled
        if not isinstance(item.ref, Path):
            # Google puts a photo into the ZIP once per album it is in.
            key = (item.name.lower(), item.size,
                   getattr(item.ref, "CRC", None), item.taken)
            if key in listed:
                continue
            listed.add(key)
        if is_there(item):
            known.append(item)
            continue
        if isinstance(item.ref, Path):
            hashes = importer.cache.hashes_for_size(item.size)
            if hashes or by_size[item.size]:
                try:
                    sha1 = fb.compute_hash(item.ref)
                    others = {h if isinstance(h, str) else fb.compute_hash(h)
                              for h in by_size[item.size]}
                except OSError:  # let the transfer report it
                    new.append(item)
                    continue
                by_size[item.size] = list(others | {sha1})
                if sha1 in hashes:
                    known.append(item)
                    continue
                if sha1 in others:  # the same photo twice in this folder
                    continue
            else:
                by_size[item.size].append(item.ref)
        new.append(item)

    return Check(new, known)


# ---------------------------------------------------------------------------
# Transfer
# ---------------------------------------------------------------------------

@dataclass
class Progress:
    files: int          # finished
    total_files: int
    bytes: int
    total_bytes: int
    latest: Path | None = None  # newest file in the destination


@dataclass
class Result:
    photos: int = 0
    videos: int = 0
    # What turned out to be there already, under another name.
    doubles: list[Item] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    folders: list[Path] = field(default_factory=list)   # month folders with news
    latest: list[Path] = field(default_factory=list)    # up to three new photos
    ended: str = "done"     # "done", "cancelled", "unplugged" or "stuck"

    @property
    def total(self) -> int:
        return self.photos + self.videos


def _check_space(source: Source, items: list[Item], dest: Path) -> None:
    needed = sum(i.size for i in items) + SPARE_BYTES
    free = shutil.disk_usage(dest).free
    if free < needed:
        raise NotEnoughSpace(needed, free)
    if items and not isinstance(source, FolderSource):
        # Everything passes through a temporary folder, one batch at a time.
        needed = max(i.size for i in items) + BATCH_BYTES + SPARE_BYTES
        free = shutil.disk_usage(tempfile.gettempdir()).free
        if free < needed:
            raise NotEnoughSpace(needed, free)


def transfer(source: Source, items: list[Item], importer: fb.Importer,
             on_progress: Callable[[Progress], None] = lambda p: None,
             cancelled: Callable[[], bool] = lambda: False) -> Result:
    """Bring items over and sort them in. Never touches anything on a phone."""
    _check_space(source, items, importer.dest)
    result = Result()
    progress = Progress(0, len(items), 0, max(1, sum(i.size for i in items)))
    arrived: list[Item] = []
    folders: dict[Path, None] = {}
    failed_before = importer.stats.errors

    def on_bytes(n: int) -> None:
        progress.bytes += n
        on_progress(progress)

    def on_file(item: Item, outcome: str, target: Path | None) -> None:
        if outcome == "new":
            arrived.append(item)
            folders[target.parent] = None
            progress.latest = target
            if not is_video(target.name):
                result.latest = (result.latest + [target])[-3:]
        elif outcome == "duplicate":
            result.doubles.append(item)
        on_progress(progress)

    try:
        if isinstance(source, FolderSource):
            _from_folder(source, items, importer, progress, on_bytes, on_file, cancelled)
        else:
            _from_afar(source, items, importer, result, progress, on_bytes,
                       on_file, cancelled)
    except fb.Cancelled:
        result.ended = "cancelled"
    except devices.DeviceGone:      # also a memory card that was taken out
        result.ended = "unplugged"
    except devices.DeviceStuck:
        result.ended = "stuck"
    except OSError:
        if not importer.dest.is_dir():
            raise DestinationGone from None
        raise
    if result.failed or importer.stats.errors > failed_before:
        if not importer.dest.is_dir():
            raise DestinationGone

    result.photos, result.videos = count_media(arrived)
    if importer.stats.errors > failed_before:
        result.failed += importer.stats.error_messages[-(importer.stats.errors
                                                         - failed_before):]
    result.folders = sorted(folders)
    return result


def _from_folder(source, items, importer, progress, on_bytes, on_file, cancelled):
    by_path = {item.ref: item for item in items}

    def done(src: Path, outcome: str, target: Path | None) -> None:
        if outcome == "error" and source.is_gone():
            raise devices.DeviceGone
        progress.files += 1
        on_file(by_path[src], outcome, target)

    paths = list(by_path)
    for start in range(0, len(paths), 100):
        importer.add(paths[start:start + 100], copy=source.keep_originals,
                     on_bytes=on_bytes, on_file=done, cancelled=cancelled)
        importer.save(every=10)


def _from_afar(source, items, importer, result, progress, on_bytes, on_file, cancelled):
    """Phone and ZIP: copy to a temporary folder first, then sort in."""
    with tempfile.TemporaryDirectory(prefix="FolderBuddy-") as tmp:
        batch: dict[Path, Item] = {}
        batch_bytes = 0

        def sort_in() -> None:
            nonlocal batch_bytes
            if batch:
                importer.add(list(batch), copy=False,
                             on_file=lambda src, outcome, target:
                             on_file(batch[src], outcome, target))
                importer.save(every=10)
            batch.clear()
            batch_bytes = 0

        try:
            for number, item in enumerate(items):
                if cancelled():
                    raise fb.Cancelled
                folder = Path(tmp, str(number))
                folder.mkdir()
                before = progress.bytes
                try:
                    for path in source.fetch(item, folder, on_bytes, cancelled):
                        batch[path] = item
                except devices.SaveFailed as e:
                    result.failed.append(f"{item.name}: {e}")
                progress.files += 1
                progress.bytes = before + item.size
                on_bytes(0)
                batch_bytes += item.size
                if len(batch) >= BATCH_FILES or batch_bytes >= BATCH_BYTES:
                    sort_in()
        finally:
            sort_in()  # what has arrived counts, whatever happened after it


# ---------------------------------------------------------------------------
# Downloads
# ---------------------------------------------------------------------------

@dataclass
class Download:
    """Something with photos in the Downloads folder."""
    title: str
    source: Source
    check: Check
    when: datetime


def download_running(folder: Path) -> bool:
    """Is a browser still loading something? What an aborted download left
    behind some time ago doesn't count."""
    for entry in folder.iterdir():
        if entry.suffix.lower() not in (".download", ".crdownload", ".part"):
            continue
        try:
            parts = [entry, *(entry.iterdir() if entry.is_dir() else ())]
            if time.time() - max(p.stat().st_mtime for p in parts) < 120:
                return True
        except OSError:  # finished this very moment
            continue
    return False


def find_downloads(folder: Path, importer: fb.Importer,
                   cancelled: Callable[[], bool] | None = None) -> list[Download]:
    """Folders, ZIP files and loose photos in Downloads, newest first."""
    found: list[tuple[str, Source, float]] = []
    loose: list[tuple[float, Path]] = []
    for entry in sorted(folder.iterdir()):
        if entry.name.startswith("."):
            continue
        try:
            stat = entry.stat()
            when = max(stat.st_mtime, getattr(stat, "st_birthtime", 0))
            if entry.is_dir():
                if entry.suffix.lower() in fb.SKIPPED_FOLDERS:
                    continue
                found.append((entry.name, FolderSource.from_folder(
                    entry, 20_000, cancelled), when))
            elif entry.suffix.lower() == ".zip":
                found.append((entry.stem, ZipSource(entry), when))
            elif is_media(entry.name):
                loose.append((when, entry))
        except (OSError, BadSource) as e:
            log.warning("Lasse %s aus: %s", entry, e)
    if loose:
        found.append(("Einzelne Fotos", FolderSource([p for _, p in loose],
                                                     "Einzelne Fotos"),
                      max(when for when, _ in loose)))

    downloads = []
    for title, source, when in found:
        try:
            result = check(source, importer, cancelled)
        except BadSource:
            continue
        if result.new or result.known:
            downloads.append(Download(title, source, result,
                                      datetime.fromtimestamp(when)))
    return sorted(downloads, key=lambda d: d.when, reverse=True)

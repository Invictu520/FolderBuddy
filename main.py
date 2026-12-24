#!/usr/bin/env python3
"""
FolderBuddy — sort photos and videos by capture date.

Reads EXIF / QuickTime / XMP / IPTC metadata via exiftool, with filesystem
mtime as a last-resort fallback. Moves (or copies) files into:

    <dest>/<YEAR>_<suffix>/<Month>/<filename>

Key features
------------
* Persistent SHA-1 cache of the destination — only new or changed files get
  re-hashed on subsequent runs.
* Size-based prefilter — source files whose size doesn't appear anywhere in
  the destination are never hashed at all (they can't be duplicates).
* Batched exiftool calls — one process for hundreds of files instead of one
  per file (huge Windows speedup).
* Atomic transfer — copy to <dst>.partial, hash-verify, rename, then delete
  the source. An interrupted run never leaves a half-written file at the
  destination.
* Locale-stable month names — folders are always English (`March`, never
  `März`), regardless of system locale.
* Dry-run + CSV log of every action.
* Settings file (folderbuddy.ini next to this script) so a plain
  `python main.py` remembers destination, suffix and mode.
* Detects camera cards / cameras (drives with a DCIM folder) as source.
* German end-of-run summary per month, plus a list of ignored file types.

A window with all options lives in gui.py, the simple app in app.py. Both use the
`Importer` class below.

Requires: Python 3.9+ and the `exiftool` binary (on PATH or next to this
script). `tqdm` is optional and only used for progress bars on the console.
"""

from __future__ import annotations

import argparse
import configparser
import csv
import errno
import hashlib
import json
import logging
import mmap
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, asdict, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterator

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

try:
    from tqdm import tqdm
except ImportError:  # progress bars are a nice-to-have, not a requirement
    def tqdm(iterable, **_kwargs):
        return iterable


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SUPPORTED_EXTENSIONS = {
    # images
    ".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".tif", ".gif", ".heic", ".heif",
    ".hif", ".webp", ".avif", ".jxl",
    # video
    ".mp4", ".mov", ".avi", ".mkv", ".hevc", ".webm", ".3gp", ".wmv", ".m4v",
    ".mts", ".m2ts",
    # raw
    ".cr2", ".cr3", ".nef", ".arw", ".dng", ".rw2", ".orf", ".raf",
}

# Locale-independent month names. Matches existing folders like 2025_Daniel/March.
ENGLISH_MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]

GERMAN_MONTHS = [
    "Januar", "Februar", "März", "April", "Mai", "Juni",
    "Juli", "August", "September", "Oktober", "November", "Dezember",
]

# Capture-time first; ModifyDate / FileModifyDate only as last resort.
# CreationDate is what iPhones write into videos: unlike CreateDate it survives
# trimming and re-exporting.
PRIORITY_KEYS = [
    "DateTimeOriginal", "DateTimeDigitized", "CreationDate", "CreateDate",
    "QuickTime:CreateDate", "MediaCreateDate", "TrackCreateDate",
    "XMP:DateCreated", "XMP:CreateDate",
    "IPTC:DateCreated", "IPTC:DigitalCreationDate",
    "ModifyDate", "FileModifyDate",
]

EXIFTOOL_TAGS = [
    "-EXIF:DateTimeOriginal", "-EXIF:DateTimeDigitized", "-EXIF:CreateDate",
    "-QuickTime:CreationDate", "-QuickTime:CreateDate",
    "-QuickTime:MediaCreateDate", "-QuickTime:TrackCreateDate",
    "-XMP:DateCreated", "-XMP:CreateDate",
    "-IPTC:DateCreated", "-IPTC:DigitalCreationDate",
    "-EXIF:ModifyDate", "-FileModifyDate",
]

DATE_FORMATS = ("%Y-%m-%d %H:%M:%S%z", "%Y-%m-%d %H:%M:%S")

# Files that show up on cards / in folders but are never worth reporting as
# "ignored" (system junk, our own bookkeeping).
NOISE_FILES = {"thumbs.db", "desktop.ini", ".ds_store"}

HASH_BLOCK_SIZE = 1 << 20      # 1 MiB
EXIFTOOL_BATCH_SIZE = 500      # files per exiftool invocation
DEFAULT_CACHE_NAME = ".folderbuddy_cache.json"

# Seconds. Drives round the time of a file: exFAT to 0.01 s, FAT32 to 2 s.
MTIME_TOLERANCE = 2.0

# Folder with the files that ship with FolderBuddy (exiftool, pictures). In the
# packaged app that is a folder inside the app.
APP_DIR = Path(getattr(sys, "_MEIPASS", None) or Path(__file__).resolve().parent)
CONFIG_PATH = APP_DIR / "folderbuddy.ini"
CONFIG_SECTION = "FolderBuddy"

# Month folder styles: "name" -> March (default, matches the existing
# archive), "number" -> 03_March (sorts correctly in Explorer),
# "german" -> 03_März (the app's default).
MONTH_STYLES = ("name", "number", "german")

# progress(phase, done, total) — used by the GUI instead of tqdm.
ProgressFn = Callable[[str, int, int], None]

log = logging.getLogger("folderbuddy")


def _norm(p: Path | str) -> str:
    """Normalize a path for case-insensitive equality on Windows."""
    return os.path.normcase(os.path.normpath(str(p)))


# ---------------------------------------------------------------------------
# Settings file
# ---------------------------------------------------------------------------

DEFAULT_SETTINGS = {
    "source": "",
    "dest": "",
    "year_suffix": "Daniel",
    "copy": False,
    "month_style": "name",
    "log_file": "",
    "drive": "",        # the app for Windows notes which drive the photos are on
}


def load_settings(path: Path | None = None) -> dict:
    """Read folderbuddy.ini; missing keys fall back to DEFAULT_SETTINGS."""
    path = path or CONFIG_PATH
    settings = dict(DEFAULT_SETTINGS)
    cp = configparser.ConfigParser(interpolation=None)
    try:
        cp.read(path, encoding="utf-8")
    except (configparser.Error, OSError) as e:
        log.warning("Einstellungsdatei %s nicht lesbar (%s) — nutze Standardwerte", path, e)
        return settings
    if not cp.has_section(CONFIG_SECTION):
        return settings
    sec = cp[CONFIG_SECTION]
    for key, default in DEFAULT_SETTINGS.items():
        if key not in sec:
            continue
        if isinstance(default, bool):
            try:
                settings[key] = sec.getboolean(key)
            except ValueError:
                pass
        else:
            settings[key] = sec.get(key)
    if settings["month_style"] not in MONTH_STYLES:
        settings["month_style"] = "name"
    return settings


def save_settings(settings: dict, path: Path | None = None) -> None:
    path = path or CONFIG_PATH
    cp = configparser.ConfigParser(interpolation=None)
    cp[CONFIG_SECTION] = {
        k: ("yes" if v is True else "no" if v is False else str(v or ""))
        for k, v in settings.items() if k in DEFAULT_SETTINGS
    }
    with open(path, "w", encoding="utf-8") as f:
        cp.write(f)


# ---------------------------------------------------------------------------
# Finding exiftool and camera cards
# ---------------------------------------------------------------------------

def find_exiftool() -> str | None:
    """exiftool next to this script wins (no PATH fiddling needed), then PATH."""
    # Not "exiftool(-k).exe": that build waits for a key press and would hang.
    for name in ("exiftool.exe", "exiftool", "exiftool/exiftool.exe"):
        candidate = APP_DIR / name
        if candidate.is_file():
            return str(candidate)
    return shutil.which("exiftool")


def exiftool_command() -> list[str] | None:
    """How to start exiftool, or None if there is none.

    The Mac app ships exiftool's Perl version in a folder of its own; macOS
    brings the Perl that runs it.
    """
    script = APP_DIR / "exiftool" / "exiftool"
    if script.is_file():
        for perl in ("/usr/bin/perl", shutil.which("perl")):
            if perl and os.access(perl, os.X_OK):
                return [perl, str(script)]
    exe = find_exiftool()
    return [exe] if exe else None


def find_camera_sources(roots: list[Path] | None = None) -> list[Path]:
    """Return DCIM folders on attached drives (SD cards, cameras, USB sticks).

    Phones that connect via MTP (most Android phones, iPhones) don't show up
    as a drive with a path and therefore can't be found here.
    """
    if roots is None:
        if os.name == "nt":
            # Empty card-reader slots must not pop up "no disk in drive" dialogs.
            try:
                import ctypes
                ctypes.windll.kernel32.SetErrorMode(1)  # SEM_FAILCRITICALERRORS
            except (ImportError, AttributeError, OSError):
                pass
            roots = [Path(f"{letter}:\\") for letter in "DEFGHIJKLMNOPQRSTUVWXYZ"]
        else:
            roots = []
            for base in ("/media", "/run/media", "/Volumes", "/mnt"):
                b = Path(base)
                try:
                    for child in b.iterdir():
                        roots.append(child)
                        if child.is_dir() and base != "/Volumes":
                            roots.extend(c for c in child.iterdir() if c.is_dir())
                except OSError:
                    continue
    found = []
    for root in roots:
        dcim = root / "DCIM"
        try:
            if dcim.is_dir():
                found.append(dcim)
        except OSError:  # e.g. empty card reader slot on Windows
            continue
    return found


def open_folder(path: Path) -> None:
    """Open a folder in Explorer / Finder / the file manager."""
    try:
        if os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except OSError as e:
        log.warning("Ordner konnte nicht geöffnet werden: %s", e)


# Things that look like a file in Finder but are folders: Apple's photo
# libraries (they belong to the Photos app), programs (full of icons), and
# downloads that Safari hasn't finished yet.
SKIPPED_FOLDERS = (".photoslibrary", ".app", ".download")

# Folders on drives that hold photos nobody wants: the ones that have been thrown
# away, and the tiny pictures that Sony cameras make of every video.
SKIPPED_NAMES = {"__macosx", "$recycle.bin", "system volume information", "thmbnl"}


def walk_files(root: Path) -> Iterator[Path]:
    """All files below root, without the junk nobody wants sorted.

    Skips SKIPPED_FOLDERS, SKIPPED_NAMES and hidden files: macOS leaves a
    "._IMG_1.JPG" next to every photo on USB drives, which looks like a photo but
    isn't one. Also leaves out M4ROOT/SUB on memory cards from Sony, where there is
    a small copy of every video for editing on slow computers.
    """
    for folder, subfolders, names in os.walk(root):
        on_card = os.path.basename(folder).upper() == "M4ROOT"
        subfolders[:] = [d for d in subfolders
                         if not d.startswith(".") and d.lower() not in SKIPPED_NAMES
                         and not d.lower().endswith(SKIPPED_FOLDERS)
                         and not (on_card and d.upper() == "SUB")]
        for name in names:
            if name.startswith("."):
                continue
            path = Path(folder, name)
            if os.path.isfile(path):  # unlike Path.is_file(), never raises
                yield path


def safe_name(name: str) -> str:
    """The name of a file from a phone or a ZIP file, as Windows can store it.
    "Bild 12:30?.jpg" is a fine name for Android and for a Mac."""
    if os.name != "nt":
        return name
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).rstrip(" .")
    if not name or re.fullmatch(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", name, re.I):
        name = "_" + name       # those names belong to Windows itself
    return name


# ---------------------------------------------------------------------------
# Hashing
# ---------------------------------------------------------------------------

def compute_hash(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(HASH_BLOCK_SIZE), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Persistent hash cache
# ---------------------------------------------------------------------------

@dataclass
class CacheEntry:
    size: int
    mtime: float
    sha1: str


class HashCache:
    """Persistent (path -> size, mtime, sha1) map for the destination tree.

    Keys are paths relative to dest_root, so the cache survives if the drive
    is remounted under a different letter. On reconcile, entries are validated
    against the filesystem: stale entries (size or mtime changed) get rehashed,
    missing files get dropped, and new files get hashed and added.

    Also maintains an in-memory `size -> {sha1, ...}` index for the size
    prefilter — a source file whose size doesn't appear here can't be a
    duplicate of anything we already have, so we don't bother hashing it.

    With `reconcile(lazy=True)` the same goes for the destination: a file there
    is only hashed once somebody asks for its size. That makes the first look
    at a drive full of photos a matter of seconds instead of half an hour.
    """

    def __init__(self, dest_root: Path, cache_path: Path):
        self.dest_root = dest_root
        self.cache_path = cache_path
        self.entries: dict[str, CacheEntry] = {}
        self._size_index: dict[int, set[str]] = {}
        self._unread: dict[int, list[str]] = {}  # size -> files without a sha1
        self._dirty = False

    @classmethod
    def load(cls, dest_root: Path, cache_path: Path) -> "HashCache":
        cache = cls(dest_root, cache_path)
        if cache_path.exists():
            try:
                with cache_path.open("r", encoding="utf-8") as f:
                    raw = json.load(f)
                for rel, entry in raw.items():
                    cache.entries[rel] = CacheEntry(**entry)
                log.info("%d Cache-Einträge geladen aus %s",
                         len(cache.entries), cache_path)
            except (json.JSONDecodeError, OSError, TypeError, KeyError) as e:
                log.warning("Cache-Datei unlesbar (%s) — wird neu aufgebaut", e)
        return cache

    def save(self) -> None:
        if not self._dirty:
            return
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.cache_path.with_suffix(self.cache_path.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump({rel: asdict(e) for rel, e in self.entries.items()
                       if e.sha1}, f)
        _rename(tmp, self.cache_path)
        self._dirty = False
        log.debug("Saved %d cache entries to %s",
                  len(self.entries), self.cache_path)

    def rebuild_size_index(self) -> None:
        self._size_index.clear()
        for e in self.entries.values():
            if e.sha1:
                self._size_index.setdefault(e.size, set()).add(e.sha1)

    def hashes_for_size(self, size: int) -> set[str]:
        for rel in self._unread.pop(size, ()):
            entry = self.entries.get(rel)
            if entry is not None:
                self._hash(rel, entry.size, entry.mtime)
        return self._size_index.get(size, set())

    def _hash(self, rel: str, size: int, mtime: float) -> None:
        full = self.dest_root / rel
        try:
            self.add(rel, size, mtime, compute_hash(full))
        except OSError as e:
            log.warning("Konnte %s nicht lesen: %s", full, e)

    def add(self, rel_path: str, size: int, mtime: float, sha1: str) -> None:
        self.entries[rel_path] = CacheEntry(size=size, mtime=mtime, sha1=sha1)
        self._size_index.setdefault(size, set()).add(sha1)
        self._dirty = True

    def discard_path(self, rel_path: str) -> None:
        if rel_path in self.entries:
            del self.entries[rel_path]
            self._dirty = True

    def reconcile(self, supported_exts: set[str], no_progress: bool = False,
                  progress: ProgressFn | None = None, lazy: bool = False) -> None:
        log.info("Durchsuche Zielordner: %s", self.dest_root)
        if progress:
            progress("Zielordner wird durchsucht…", 0, 0)

        on_disk: dict[str, tuple[int, float]] = {}
        for path in walk_files(self.dest_root):
            if path.suffix.lower() not in supported_exts:
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            try:
                rel = str(path.relative_to(self.dest_root))
            except ValueError:
                continue
            on_disk[rel] = (st.st_size, st.st_mtime)

        # Drop cache entries for files that no longer exist on disk.
        gone = [rel for rel in self.entries if rel not in on_disk]
        for rel in gone:
            self.discard_path(rel)
        if gone:
            log.info("%d Cache-Einträge entfernt (Dateien gibt es nicht mehr).",
                     len(gone))

        # Identify files that need (re)hashing.
        to_hash: list[str] = []
        for rel, (size, mtime) in on_disk.items():
            entry = self.entries.get(rel)
            if (entry is None
                    or entry.size != size
                    or abs(entry.mtime - mtime) > MTIME_TOLERANCE):
                to_hash.append(rel)

        if not to_hash:
            log.info("Cache aktuell — %d Dateien im Zielordner bekannt.", len(self.entries))
            self.rebuild_size_index()
            return

        if lazy:
            for rel in to_hash:
                self.discard_path(rel)  # what we knew is out of date
                size, mtime = on_disk[rel]
                self.entries[rel] = CacheEntry(size, mtime, "")
                self._unread.setdefault(size, []).append(rel)
            log.info("%d Dateien im Zielordner, %d davon noch nicht eingelesen.",
                     len(self.entries), len(to_hash))
            self.rebuild_size_index()
            return

        log.info("Lese %d neue/geänderte Dateien im Zielordner ein…", len(to_hash))
        for i, rel in enumerate(tqdm(to_hash, desc="Indexing destination",
                                     unit="file",
                                     disable=no_progress or progress is not None)):
            if progress:
                progress("Zielordner wird eingelesen (nur beim ersten Mal langsam)…",
                         i, len(to_hash))
            self._hash(rel, *on_disk[rel])

        self.rebuild_size_index()
        log.info("Zielordner eingelesen: %d Dateien.", len(self.entries))


# ---------------------------------------------------------------------------
# Date extraction (batched exiftool)
# ---------------------------------------------------------------------------

class ExiftoolMissing(RuntimeError):
    def __init__(self):
        super().__init__(
            "exiftool wurde nicht gefunden. Lade es von https://exiftool.org/ "
            "herunter, benenne 'exiftool(-k).exe' in 'exiftool.exe' um und lege "
            "es (samt Ordner 'exiftool_files') in den FolderBuddy-Ordner.")


def _parse_exif_date(data: dict) -> tuple[datetime | None, str | None]:
    """Pick the best date from an exiftool JSON record. Returns (dt, source_key)."""
    # Mirror XMP/QuickTime fallbacks into the generic keys so the priority list works.
    if not data.get("DateTimeOriginal") and data.get("XMP:DateCreated"):
        data["DateTimeOriginal"] = data["XMP:DateCreated"]
    if not data.get("CreateDate"):
        if data.get("XMP:CreateDate"):
            data["CreateDate"] = data["XMP:CreateDate"]
        elif data.get("QuickTime:CreateDate"):
            data["CreateDate"] = data["QuickTime:CreateDate"]

    for key in PRIORITY_KEYS:
        val = data.get(key)
        if not val:
            continue
        for fmt in DATE_FORMATS:
            try:
                dt = datetime.strptime(val, fmt)
                if dt.tzinfo is not None:
                    # Convert to local naive — folder structure is local-time-based.
                    dt = dt.astimezone().replace(tzinfo=None)
                return dt, key
            except ValueError:
                continue
    return None, None


# IMG-20230415-WA0001.jpg, 2023-04-15 12.34.56.jpg, 20230415_123456.mp4 …
_DATE_IN_NAME = re.compile(
    r"(?<!\d)((?:19[89]|20\d)\d)([-_.]?)(0[1-9]|1[0-2])\2(0[1-9]|[12]\d|3[01])"
    r"(?=\d{6}(?!\d)|(?!\d))")


def date_from_name(name: str) -> datetime | None:
    """The date in a file name, if there is a believable one.

    Pictures from WhatsApp and screenshots often carry no capture date, and
    after a download from the cloud their file date is the day of the download.
    """
    m = _DATE_IN_NAME.search(name)
    if not m:
        return None
    try:
        dt = datetime(int(m[1]), int(m[3]), int(m[4]))
    except ValueError:  # 31 February
        return None
    return dt if dt <= datetime.now() + timedelta(days=1) else None


def fallback_date(path: Path) -> tuple[datetime, str]:
    """Best guess for a file without a capture date: its name, then mtime."""
    dt = date_from_name(path.name)
    if dt is not None:
        return dt, "filename"
    try:
        return datetime.fromtimestamp(path.stat().st_mtime), "FS:mtime"
    except OSError:
        return datetime.now(), "FS:now"


# The command line and gui.py insist on exiftool and explain how to get it. The
# simple app can't expect that from its users: it sets this to True and carries on
# with simple_date() whenever exiftool doesn't deliver, for example should a
# future macOS no longer bring the Perl that runs it.
DATES_WITHOUT_EXIFTOOL = False


def _tiff_date(data: bytes) -> datetime | None:
    """DateTimeOriginal (or the next best date) from a raw EXIF block."""
    order = {b"II*\0": "<", b"MM\0*": ">"}.get(data[:4])
    if order is None:
        return None

    def entries(offset: int) -> dict[int, tuple[int, bytes]]:
        found = {}
        (count,) = struct.unpack_from(order + "H", data, offset)
        for i in range(count):
            tag, _type, n, value = struct.unpack_from(
                order + "HHI4s", data, offset + 2 + 12 * i)
            found[tag] = (n, value)
        return found

    try:
        main_ifd = entries(struct.unpack_from(order + "I", data, 4)[0])
        exif = (entries(struct.unpack(order + "I", main_ifd[0x8769][1])[0])
                if 0x8769 in main_ifd else {})
        # DateTimeOriginal, DateTimeDigitized, ModifyDate
        for ifd, tag in ((exif, 0x9003), (exif, 0x9004), (main_ifd, 0x0132)):
            if tag in ifd:
                start = struct.unpack(order + "I", ifd[tag][1])[0]
                text = data[start:start + 19].decode("ascii", "replace")
                try:
                    return datetime.strptime(text, "%Y:%m:%d %H:%M:%S")
                except ValueError:
                    continue
    except struct.error:
        pass
    return None


def _movie_date(data: mmap.mmap) -> datetime | None:
    """Recording date of a MOV/MP4 file, in local time."""
    pos = 0
    while pos + 8 <= len(data):  # look for the "moov" part, often at the end
        size, kind = struct.unpack_from(">I4s", data, pos)
        if size == 1:
            (size,) = struct.unpack_from(">Q", data, pos + 8)
        if kind == b"moov":
            moov = data[pos:pos + size]
            break
        if size < 8:
            return None
        pos += size
    else:
        return None
    if b"com.apple.quicktime.creationdate" in moov:
        m = re.search(rb"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4}", moov)
        if m:
            dt = datetime.strptime(m[0].decode(), "%Y-%m-%dT%H:%M:%S%z")
            return dt.astimezone().replace(tzinfo=None)
    at = moov.find(b"mvhd")
    if at < 0:
        return None
    seconds = (struct.unpack_from(">Q", moov, at + 8)[0] if moov[at + 4] == 1
               else struct.unpack_from(">I", moov, at + 8)[0])
    if not seconds:
        return None
    dt = datetime(1904, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=seconds)
    return dt.astimezone().replace(tzinfo=None)


def simple_date(path: Path) -> datetime | None:
    """Capture date without exiftool, for what phones produce: JPEG, HEIC, PNG,
    DNG, MOV and MP4."""
    try:
        with open(path, "rb") as f, \
                mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
            suffix = path.suffix.lower()
            if suffix in (".mov", ".mp4", ".m4v", ".3gp"):
                return _movie_date(data)
            if suffix == ".png":
                at = data.find(b"eXIf")
                return _tiff_date(data[at + 4:at + 65536]) if at >= 0 else None
            if data[:4] in (b"II*\0", b"MM\0*"):  # DNG and most other raw files
                return _tiff_date(data[:])
            at = data.find(b"Exif\0\0")  # JPEG and HEIC
            while at >= 0:
                dt = _tiff_date(data[at + 6:at + 6 + 65536])
                if dt is not None:
                    return dt
                at = data.find(b"Exif\0\0", at + 1)
    except (OSError, ValueError, OverflowError, struct.error):  # e.g. empty file
        pass
    return None


def read_dates_batch(paths: list[Path], progress: ProgressFn | None = None
                     ) -> dict[Path, tuple[datetime, str]]:
    """Read capture dates for many files in one or a few exiftool calls.

    Falls back to a date in the file name and then to the filesystem mtime
    for any file exiftool can't extract a date from.
    """
    result: dict[Path, tuple[datetime, str]] = {}
    if not paths:
        return result

    for chunk_start in range(0, len(paths), EXIFTOOL_BATCH_SIZE):
        chunk = paths[chunk_start:chunk_start + EXIFTOOL_BATCH_SIZE]
        if progress:
            progress("Aufnahmedaten werden gelesen…", chunk_start, len(paths))
        # Build a normalized lookup table for matching exiftool's SourceFile
        # output back to our original Path objects (Windows: forward vs back slashes).
        norm_to_path = {_norm(p): p for p in chunk}

        # Args-file avoids command-line length limits and handles Unicode safely.
        with tempfile.NamedTemporaryFile(
            "w", suffix=".txt", delete=False, encoding="utf-8"
        ) as tf:
            argfile = Path(tf.name)
            for p in chunk:
                tf.write(str(p) + "\n")

        try:
            cmd = [
                *(exiftool_command() or ["exiftool"]),
                "-charset", "filename=utf8",
                "-api", "QuickTimeUTC",
                "-api", "LargeFileSupport=1",
                "-s", "-json",
                "-d", "%Y-%m-%d %H:%M:%S%z",
                *EXIFTOOL_TAGS,
                "-@", str(argfile),
            ]
            try:
                r = subprocess.run(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", errors="replace",
                    # No black console window flashing up behind the GUI.
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    # One damaged file must not hold up everything for ever.
                    timeout=(60 + 2 * len(chunk) if DATES_WITHOUT_EXIFTOOL
                             else None),
                )
            except (OSError, subprocess.TimeoutExpired) as e:
                if not DATES_WITHOUT_EXIFTOOL:
                    if isinstance(e, FileNotFoundError):
                        raise ExiftoolMissing()
                    raise
                log.warning("exiftool läuft nicht (%s), lese die Daten selbst", e)
                continue

            if r.returncode != 0:
                log.warning("exiftool meldet Code %d: %s",
                            r.returncode, r.stderr.strip()[:500])

            if r.stdout.strip():
                try:
                    items = json.loads(r.stdout)
                except json.JSONDecodeError as e:
                    log.warning("exiftool-Ausgabe nicht lesbar: %s", e)
                    items = []

                for item in items:
                    src = item.get("SourceFile")
                    if not src:
                        continue
                    orig = norm_to_path.get(_norm(src))
                    if orig is None:
                        continue
                    dt, key = _parse_exif_date(item)
                    # FileModifyDate is only the mtime again: a date in the
                    # file name is better than that.
                    if dt is not None and key != "FileModifyDate":
                        result[orig] = (dt, key)
        finally:
            try:
                argfile.unlink()
            except OSError:
                pass

    for p in paths:
        if p not in result:
            dt = simple_date(p) if DATES_WITHOUT_EXIFTOOL else None
            result[p] = (dt, "simple") if dt is not None else fallback_date(p)

    return result


# ---------------------------------------------------------------------------
# Atomic transfer
# ---------------------------------------------------------------------------

class Cancelled(Exception):
    """The user pressed "Abbrechen"."""


def _flush(fd: int) -> None:
    try:
        fcntl.fcntl(fd, fcntl.F_FULLFSYNC)  # macOS: including the drive's own cache
    except (AttributeError, OSError):       # other systems, some drives
        os.fsync(fd)


def _wait_until_written(f) -> None:
    """Return when the data is on the drive, not just on its way there."""
    f.flush()
    _flush(f.fileno())


def _rename(src: Path, dst: Path, careful: bool = False) -> None:
    """Give a file its final name, replacing an older one.

    On Windows, virus scanners and the search index like to have a look at new
    files, and in the meantime nobody may rename them. So try for a few seconds.
    With `careful` the new name is on the drive as well when this returns.
    """
    for pause in (.05, .1, .2, .5, 1, 2, 0):
        try:
            if careful and os.name == "nt":
                import ctypes
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                # MOVEFILE_REPLACE_EXISTING, MOVEFILE_WRITE_THROUGH
                if not kernel32.MoveFileExW(str(src), str(dst), 1 | 8):
                    raise ctypes.WinError(ctypes.get_last_error())
            else:
                os.replace(src, dst)
            return
        except PermissionError:
            if os.name != "nt" or not pause:
                raise
            time.sleep(pause)


def _wait_until_listed(dst: Path) -> None:
    """The same for the entries in the folders that lead to the file (month,
    year, destination). FAT32 in particular takes its time with them, and
    without them nobody finds the file again."""
    if os.name == "nt":
        return  # folders can't be opened there; _rename() has taken care of it
    for folder in list(dst.parents)[:3]:
        fd = os.open(folder, os.O_RDONLY)   # raises if the drive is gone
        try:
            _flush(fd)
        except OSError as e:
            if e.errno not in (errno.EINVAL, errno.ENOTSUP):
                raise
            os.sync()                       # not for folders on this drive
        finally:
            os.close(fd)


def _copy_dates(src: Path, dst: Path) -> None:
    """Dates and permissions, as far as the destination knows them. Drives with
    a Windows format (exFAT, FAT32) don't know everything a Mac wants to store
    there; that's no reason to do without the photo."""
    try:
        shutil.copystat(src, dst)
    except OSError as e:
        log.debug("Nicht alle Angaben übernommen für %s: %s", dst, e)
        try:
            stat = src.stat()
            os.utime(dst, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        except OSError as e:
            log.warning("Dateidatum nicht übernommen für %s: %s", dst, e)


def safe_transfer(src: Path, dst: Path, copy: bool,
                  expected_hash: str | None = None,
                  on_bytes: Callable[[int], None] | None = None,
                  cancelled: Callable[[], bool] | None = None,
                  careful: bool = False) -> str:
    """Copy src -> dst with hash computation; return the SHA-1 of the data.

    The file is streamed once into <dst>.partial, with SHA-1 computed during
    the copy. If `expected_hash` is provided, the copy must match it. The
    partial is then atomically renamed to its final name. On any failure the
    partial is removed and the source is left untouched.

    If `copy=False`, the source is deleted after a successful rename.

    `on_bytes(n)` is called for every chunk; `cancelled()` is asked in between
    and stops the copy with `Cancelled`.

    With `careful=True` the file only gets its final name when all of it is
    really on the drive. So if somebody pulls the cable, a photo is either
    there or missing, but never there and broken. And the source isn't deleted
    before the drive would find the file again.

    Note: hashing during read gives us the source's hash for free, which is
    plenty for dedup. It does not protect against silent disk write
    corruption — but neither did the original tool, and modern filesystems
    handle this. If you ever want stronger guarantees, re-read the
    destination after rename and compare.
    """
    dst.parent.mkdir(parents=True, exist_ok=True)
    partial = dst.with_suffix(dst.suffix + ".partial")
    h = hashlib.sha1()
    try:
        with open(src, "rb") as fsrc, open(partial, "wb") as fdst:
            while True:
                if cancelled is not None and cancelled():
                    raise Cancelled
                buf = fsrc.read(HASH_BLOCK_SIZE)
                if not buf:
                    break
                fdst.write(buf)
                h.update(buf)
                if on_bytes is not None:
                    on_bytes(len(buf))
            if careful:
                _wait_until_written(fdst)
        _copy_dates(src, partial)
        sha1 = h.hexdigest()
        if expected_hash is not None and sha1 != expected_hash:
            raise IOError(f"Hash mismatch after copy: {sha1} != {expected_hash}")
        _rename(partial, dst, careful)
    except Exception:
        if partial.exists():
            try:
                partial.unlink()
            except OSError:
                pass
        raise

    if careful:
        _wait_until_listed(dst)
    if not copy:
        try:
            src.unlink()
        except OSError as e:
            log.warning("Kopiert, aber Original konnte nicht gelöscht werden: %s: %s", src, e)

    return sha1


def unique_destination(dst_folder: Path, filename: str,
                       reserved: set[str] | None = None) -> Path:
    """Return a path inside dst_folder that doesn't exist yet, suffixing _1, _2 …

    `reserved` holds normalized paths already planned in this run, so a dry
    run shows the same names a real run would produce.
    """
    reserved = reserved if reserved is not None else set()
    base, ext = os.path.splitext(filename)
    candidate = dst_folder / filename
    counter = 1
    while candidate.exists() or _norm(candidate) in reserved:
        candidate = dst_folder / f"{base}_{counter}{ext}"
        counter += 1
    return candidate


def month_folder_name(month: int, style: str = "name") -> str:
    if style == "german":
        return f"{month:02d}_{GERMAN_MONTHS[month - 1]}"
    name = ENGLISH_MONTHS[month - 1]
    return f"{month:02d}_{name}" if style == "number" else name


def year_folder_name(year: int, suffix: str = "") -> str:
    """2026_Daniel, or just 2026 without a suffix."""
    return f"{year}_{suffix}" if suffix else str(year)


# ---------------------------------------------------------------------------
# Main transfer
# ---------------------------------------------------------------------------

@dataclass
class Stats:
    transferred: int = 0
    skipped_duplicate: int = 0
    errors: int = 0
    bytes_transferred: int = 0
    dry_run: bool = False
    copy: bool = False
    # "2026_Daniel\March" -> number of files transferred there
    per_folder: Counter = field(default_factory=Counter)
    # ".xmp" -> number of files left behind because the type isn't supported
    ignored: Counter = field(default_factory=Counter)
    error_messages: list[str] = field(default_factory=list)


def collect_source_files(src_folder: Path, exts: set[str]) -> list[Path]:
    files, _ = scan_source(src_folder, exts)
    return files


def scan_source(src_folder: Path, exts: set[str]) -> tuple[list[Path], Counter]:
    """Return supported files plus a per-extension count of everything else."""
    files: list[Path] = []
    ignored: Counter = Counter()
    for path in walk_files(src_folder):
        suffix = path.suffix.lower()
        if suffix in exts:
            files.append(path)
        elif path.name.lower() not in NOISE_FILES and suffix != ".partial":
            ignored[suffix or "(ohne Endung)"] += 1
    return files, ignored


def open_log_writer(log_path: Path):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    new_file = not log_path.exists() or log_path.stat().st_size == 0
    f = log_path.open("a", newline="", encoding="utf-8")
    writer = csv.writer(f)
    if new_file:
        writer.writerow([
            "timestamp", "action", "src", "dst", "sha1",
            "size_bytes", "date_used", "date_source", "note",
        ])
    return f, writer


def _fmt_size(n: int) -> str:
    if n >= 1e9:
        return f"{n / 1e9:.1f} GB".replace(".", ",")
    return f"{n / 1e6:.1f} MB".replace(".", ",")


def format_summary(stats: Stats) -> str:
    """Human-readable German summary of a run."""
    lines = []
    verb = "kopiert" if stats.copy else "verschoben"
    if stats.dry_run:
        lines.append("Vorschau – es wurde noch nichts verändert.")
        lines.append(f"Würden {verb}: {stats.transferred} Dateien "
                     f"({_fmt_size(stats.bytes_transferred)})")
    else:
        lines.append("Fertig!")
        lines.append(f"{verb.capitalize()}: {stats.transferred} Dateien "
                     f"({_fmt_size(stats.bytes_transferred)})")
    lines.append(f"Schon vorhanden (übersprungen): {stats.skipped_duplicate}")
    lines.append(f"Fehler: {stats.errors}")
    if stats.per_folder:
        lines.append("")
        lines.append("Ziel nach Ordner:")
        for folder in sorted(stats.per_folder):
            lines.append(f"  {folder}: {stats.per_folder[folder]}")
    if stats.ignored:
        lines.append("")
        parts = ", ".join(f"{n}× {ext}" for ext, n in stats.ignored.most_common())
        lines.append(f"Nicht unterstützt und liegen gelassen: {parts}")
    if stats.error_messages:
        lines.append("")
        lines.append("Fehlermeldungen:")
        lines.extend(f"  {m}" for m in stats.error_messages[:20])
        if len(stats.error_messages) > 20:
            lines.append(f"  … und {len(stats.error_messages) - 20} weitere")
    return "\n".join(lines)


class DestinationLost(OSError):
    """The destination disappeared, usually because its drive was unplugged."""


class Importer:
    """Sorts files into one destination folder.

    Opens the destination once (hash cache, CSV log) and can then be fed as
    often as needed: `run_transfer` hands over everything in one go, the simple
    app sends small batches while they arrive from the phone.

        with Importer(dest, year_suffix="Daniel") as importer:
            importer.add(files)
        print(format_summary(importer.stats))
    """

    def __init__(self, dest: Path | str, *, year_suffix: str = "",
                 month_style: str = "name", copy: bool = False,
                 dry_run: bool = False, log_file: Path | str | None = None,
                 cache_file: Path | str | None = None, no_cache: bool = False,
                 lazy: bool = False, careful: bool = False,
                 quiet: bool = True, progress: ProgressFn | None = None):
        self.dest = Path(dest).expanduser()
        self.lazy = lazy            # see HashCache
        self.careful = careful      # see safe_transfer
        self.year_suffix = year_suffix
        self.month_style = month_style
        self.copy = copy
        self.dry_run = dry_run
        self.no_cache = no_cache
        self.quiet = quiet
        self.progress = progress
        self.log_path = Path(log_file).expanduser() if log_file else None
        self.cache_path = (Path(cache_file).expanduser() if cache_file
                           else self.dest / DEFAULT_CACHE_NAME)
        self.stats = Stats(dry_run=dry_run, copy=copy)
        self.cache = HashCache(self.dest, self.cache_path)
        self._log_file = self._log_writer = None
        self._saved_at = time.monotonic()
        # Dry run only: nothing lands in the cache, so remember what was
        # planned to get the same names and the same duplicate decisions as a
        # real run.
        self._planned: set[str] = set()                         # target paths
        self._planned_by_size: dict[int, list[str | Path]] = {}  # sha1 or path

    # ------------------------------------------------------- open and close

    def __enter__(self) -> "Importer":
        self.open()
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def open(self) -> None:
        """Create the destination if needed and find out what's in there."""
        self.dest.mkdir(parents=True, exist_ok=True)
        if not self.no_cache:
            self.cache = HashCache.load(self.dest, self.cache_path)
        self.cache.reconcile(SUPPORTED_EXTENSIONS, no_progress=self.quiet,
                             progress=self.progress, lazy=self.lazy)

    def close(self) -> None:
        if self._log_file is not None:
            self._log_file.close()
            self._log_file = self._log_writer = None
        self.save()

    def save(self, every: float = 0) -> None:
        """Write the hash cache, so the next run knows today's files. Without
        it the next run takes longer, but nothing goes wrong. So in the middle of a
        transfer `every` so many seconds is enough: with 50,000 photos in the
        destination it takes as long as a few new ones."""
        if time.monotonic() - self._saved_at < every:
            return
        self._saved_at = time.monotonic()
        if not os.path.isdir(self.dest):
            return  # writing would create the folder again, but without the photos
        if not self.dry_run and not self.no_cache:
            try:
                self.cache.save()
            except OSError as e:
                log.warning("Cache nicht gespeichert: %s", e)

    def _log(self, action: str, src: Path, dst: Path | str, sha1: str | None,
             size: int, date: datetime | None = None, date_source: str = "",
             note: str = "") -> None:
        if self.log_path is None:
            return
        try:
            if self._log_writer is None:
                self._log_file, self._log_writer = open_log_writer(self.log_path)
            self._log_writer.writerow([
                datetime.now().isoformat(timespec="seconds"),
                action, str(src), str(dst), sha1 or "", size,
                date.isoformat() if date else "", date_source, note,
            ])
        except OSError as e:  # e.g. open in Excel; the photos matter more
            log.warning("Protokoll %s nicht beschreibbar: %s", self.log_path, e)
            self.log_path = None

    # -------------------------------------------------------------- transfer

    def add(self, files: list[Path], *, copy: bool | None = None,
            on_bytes: Callable[[int], None] | None = None,
            on_file: Callable[[Path, str, Path | None], None] | None = None,
            cancelled: Callable[[], bool] | None = None) -> None:
        """Sort files into the destination.

        `on_file(source, result, target)` is called after each file with
        "new", "duplicate" or "error". Stops with `Cancelled` when cancelled()
        returns True; everything up to then is safely in place.
        """
        copy = self.copy if copy is None else copy
        dates = read_dates_batch(files, progress=self.progress)
        for i, src in enumerate(tqdm(files, desc="Sorting media", unit="file",
                                     disable=self.quiet)):
            if cancelled is not None and cancelled():
                raise Cancelled
            if not self.dry_run and not os.path.isdir(self.dest):
                # Going on could create the folder again, on the wrong disk.
                raise DestinationLost(f"Der Zielordner ist nicht mehr da: {self.dest}")
            if self.progress:
                self.progress("Vorschau wird erstellt…" if self.dry_run
                              else "Dateien werden übertragen…", i, len(files))
            result, target = self._add_one(src, dates.get(src), copy,
                                           on_bytes, cancelled)
            if on_file is not None:
                on_file(src, result, target)

    def _error(self, src: Path, e: Exception) -> tuple[str, None]:
        self.stats.errors += 1
        self.stats.error_messages.append(f"{src.name}: {e}")
        return "error", None

    def _add_one(self, src: Path, date: tuple[datetime, str] | None, copy: bool,
                 on_bytes: Callable[[int], None] | None,
                 cancelled: Callable[[], bool] | None
                 ) -> tuple[str, Path | None]:
        try:
            size = src.stat().st_size
        except OSError as e:
            log.warning("Kann %s nicht lesen: %s", src, e)
            return self._error(src, e)

        # Size prefilter: if no destination file has this exact size, the
        # source can't be a duplicate of anything we have.
        known_hashes = self.cache.hashes_for_size(size)
        planned_same_size = self.dry_run and size in self._planned_by_size
        sha1: str | None = None
        if known_hashes or planned_same_size:
            planned_hashes: set[str] = set()
            try:
                sha1 = compute_hash(src)
                if planned_same_size:
                    planned_hashes = {h if isinstance(h, str) else compute_hash(h)
                                      for h in self._planned_by_size[size]}
                    self._planned_by_size[size] = list(planned_hashes)
            except OSError as e:
                log.warning("Kann %s nicht lesen: %s", src, e)
                return self._error(src, e)
            if sha1 in known_hashes or sha1 in planned_hashes:
                self.stats.skipped_duplicate += 1
                self._log("skipped-duplicate", src, "", sha1, size,
                          note="already in destination")
                return "duplicate", None

        # read_dates_batch always returns something; this is just a safety net.
        dt, date_source = date or fallback_date(src)
        folder = os.path.join(year_folder_name(dt.year, self.year_suffix),
                              month_folder_name(dt.month, self.month_style))
        target = unique_destination(self.dest / folder, src.name, self._planned)

        if self.dry_run:
            action = "would-copy" if copy else "would-move"
            log.debug("%s: %s -> %s  [date: %s, source: %s]",
                      action, src, target, dt.isoformat(), date_source)
            self._planned.add(_norm(target))
            self._planned_by_size.setdefault(size, []).append(sha1 or src)
        else:
            action = "copied" if copy else "moved"
            try:
                sha1 = safe_transfer(src, target, copy=copy, expected_hash=sha1,
                                     on_bytes=on_bytes, cancelled=cancelled,
                                     careful=self.careful)
            except Cancelled:
                raise
            except Exception as e:
                log.error("Übertragung fehlgeschlagen für %s: %s", src, e)
                self._log("error", src, target, sha1, size, dt, date_source, str(e))
                return self._error(src, e)
            # Update the cache so the new file is seen on subsequent runs.
            try:
                self.cache.add(str(target.relative_to(self.dest)), size,
                               target.stat().st_mtime, sha1)
            except (OSError, ValueError):
                pass

        self.stats.transferred += 1
        self.stats.bytes_transferred += size
        self.stats.per_folder[folder] += 1
        self._log(action, src, target, sha1, size, dt, date_source)
        return "new", target


def run_transfer(args: argparse.Namespace,
                 progress: ProgressFn | None = None) -> Stats:
    """Do the actual work. Raises ValueError for bad input, ExiftoolMissing
    if exiftool can't be started. Used by both the CLI and the GUI."""
    if not args.source:
        raise ValueError("Kein Quellordner angegeben.")
    if not args.dest:
        raise ValueError("Kein Zielordner angegeben.")
    src_folder = Path(args.source).expanduser()
    dst_root = Path(args.dest).expanduser()
    if not src_folder.is_dir():
        raise ValueError(f"Quellordner nicht gefunden: {src_folder}")
    if _norm(src_folder) == _norm(dst_root):
        raise ValueError("Quell- und Zielordner sind identisch.")

    with Importer(
            dst_root, year_suffix=args.year_suffix,
            month_style=getattr(args, "month_style", "name") or "name",
            copy=args.copy, dry_run=args.dry_run, log_file=args.log_file,
            cache_file=args.cache_file, no_cache=args.no_cache,
            quiet=args.quiet or progress is not None, progress=progress,
    ) as importer:
        log.info("Durchsuche Quelle: %s", src_folder)
        if progress:
            progress("Quelle wird durchsucht…", 0, 0)
        sources, importer.stats.ignored = scan_source(src_folder, SUPPORTED_EXTENSIONS)
        log.info("%d Fotos/Videos in der Quelle gefunden.", len(sources))
        if sources:
            log.info("Lese Aufnahmedaten mit exiftool…")
            importer.add(sources)
            if progress:
                progress("Fertig", len(sources), len(sources))
    return importer.stats


def transfer(args: argparse.Namespace) -> int:
    """CLI entry: run, print the German summary, return an exit code."""
    try:
        stats = run_transfer(args)
    except ValueError as e:
        log.error("%s", e)
        return 1
    except ExiftoolMissing as e:
        log.error("%s", e)
        return 2
    except DestinationLost as e:
        log.error("%s", e)
        return 1

    print()
    print(format_summary(stats))
    if getattr(args, "open", False) and not args.dry_run:
        open_folder(Path(args.dest).expanduser())
    return 0 if stats.errors == 0 else 1


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser(settings: dict | None = None) -> argparse.ArgumentParser:
    """Defaults come from folderbuddy.ini, so all options are optional once
    the destination is saved there (see --save-settings)."""
    st = settings if settings is not None else load_settings()
    p = argparse.ArgumentParser(
        prog="folderbuddy",
        description="Sort photos and videos into <year>_<suffix>/<Month>/ folders. "
                    f"Defaults are read from {CONFIG_PATH.name}.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--source", "-s", default=None,
                   help="Source folder (e.g., DCIM dump). If omitted: an attached "
                        "camera card with a DCIM folder, else the saved source.")
    p.add_argument("--dest", "-d", default=st["dest"] or None,
                   help="Destination root folder.")
    p.add_argument("--year-suffix", default=st["year_suffix"],
                   help="Appended to year folder name: <year>_<suffix>.")
    p.add_argument("--copy", action=argparse.BooleanOptionalAction,
                   default=st["copy"],
                   help="Copy instead of moving the files (--no-copy = move).")
    p.add_argument("--month-style", choices=MONTH_STYLES, default=st["month_style"],
                   help="Month folders as 'March' (name), '03_March' (number) or "
                        "'03_März' (german).")
    p.add_argument("--dry-run", action="store_true",
                   help="Print what would happen but don't touch any files.")
    p.add_argument("--log-file", default=st["log_file"] or None,
                   help="CSV log of every action (created/appended).")
    p.add_argument("--cache-file",
                   help="Hash cache JSON path "
                        f"(default: <dest>/{DEFAULT_CACHE_NAME}).")
    p.add_argument("--no-cache", action="store_true",
                   help="Ignore the persistent cache and rehash from scratch.")
    p.add_argument("--open", action="store_true",
                   help="Open the destination folder when done.")
    p.add_argument("--save-settings", action="store_true",
                   help=f"Store source, dest, suffix, copy, month style and log "
                        f"file in {CONFIG_PATH.name} as new defaults.")
    p.add_argument("--quiet", "-q", action="store_true",
                   help="Suppress progress bars.")
    p.add_argument("--verbose", "-v", action="store_true",
                   help="Verbose logging (DEBUG level).")
    return p


def resolve_source(args: argparse.Namespace, settings: dict) -> None:
    """Fill args.source if it wasn't given: a single attached camera card
    wins, otherwise the saved source folder."""
    if args.source:
        return
    cards = find_camera_sources()
    if len(cards) == 1:
        log.info("Kamera/Speicherkarte gefunden: %s", cards[0])
        args.source = str(cards[0])
    elif len(cards) > 1:
        log.info("Mehrere Karten gefunden (%s) — bitte mit --source eine wählen.",
                 ", ".join(str(c) for c in cards))
    elif settings.get("source"):
        log.info("Nutze gespeicherten Quellordner: %s", settings["source"])
        args.source = settings["source"]


def configure_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(message)s",
        datefmt="%H:%M:%S",
    )


def main(argv: list[str] | None = None) -> int:
    settings = load_settings()
    args = build_parser(settings).parse_args(argv)
    configure_logging(args.verbose)
    resolve_source(args, settings)
    if args.save_settings:
        save_settings({
            "source": args.source or settings["source"],
            "dest": args.dest,
            "year_suffix": args.year_suffix,
            "copy": args.copy,
            "month_style": args.month_style,
            "log_file": args.log_file,
        })
        log.info("Einstellungen gespeichert in %s", CONFIG_PATH)
    return transfer(args)


if __name__ == "__main__":
    sys.exit(main())

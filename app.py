#!/usr/bin/env python3
"""
FolderBuddy — the simple app, for the Mac and for Windows.

For people who want their photos on the computer and nothing else: say where the
photos are (phone, camera or folder), press the yellow button, done. Everything
that needs a decision has a sensible default; whoever sets up the computer can
change it under "Einstellungen".

Two rules for the window:
* The yellow button is always the next step. There is never more than one.
* No screen asks for something that the program can find out by itself.

The work is done by sources.py (phone, camera, folder, ZIP) and main.py (sorting).
What only Windows can tell is in system_windows.py.

    python app.py                      the window
    python app.py --check              is everything there that the app needs?
    python app.py --cli -s … -d …      main.py's command line
"""

from __future__ import annotations

import sys

import devices

# The packaged app starts itself a second time as the helper that talks to the
# phone. That one must not load the window code.
if __name__ == "__main__" and devices.HELPER_FLAG in sys.argv:
    sys.exit(devices.serve())

import html
import json
import logging
import logging.handlers
import os
import platform
import random
import re
import struct
import subprocess
import tempfile
import threading
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from PySide6.QtCore import (QBuffer, QByteArray, QEasingCurve, QLibraryInfo, QLocale,
                            QObject, QPointF, QRectF, QSize, Qt, QTimer,
                            QTranslator, QVariantAnimation, Signal, Slot)
from PySide6.QtGui import (QAction, QColor, QFont, QFontDatabase, QIcon, QImage,
                           QImageReader, QKeySequence, QPainter, QPainterPath,
                           QPen, QPixmap, QShortcut, QTransform)
from PySide6.QtWidgets import (QAbstractButton, QApplication, QCheckBox,
                               QComboBox, QFileDialog, QGridLayout,
                               QHBoxLayout, QLabel, QLineEdit, QMainWindow,
                               QMessageBox, QPushButton, QSizePolicy,
                               QStackedWidget, QVBoxLayout, QWidget)

import main as fb
import sources

if os.name == "nt":
    import system_windows as windows

__version__ = "1.4.0"

log = fb.log

# Table, paper, ink, print, sun
TABLE = QColor("#E4EBF0")
WHITE = QColor("#FFFFFF")
INK = QColor("#10263B")
FADED = QColor("#4A6075")
BLUE = QColor("#123C65")
YELLOW = QColor("#FFC53D")

STYLE = """
* { font-family: "Atkinson Hyperlegible Next"; color: #10263B; }
QWidget#table { background: #E4EBF0; }
QWidget#blue { background: #123C65; }
QWidget#blue QLabel { color: #FFFFFF; }
QLabel[role="title"] { font-size: 34px; font-weight: 700; }
QLabel[role="text"] { font-size: 19px; }
QLabel[role="small"] { font-size: 16px; color: #4A6075; }
QWidget#blue QLabel[role="small"] { color: #C4D6E6; }
QPushButton { font-size: 18px; border: none; background: transparent; }
QPushButton[role="next"] {
    background: #FFC53D; font-size: 21px; font-weight: 700;
    border: 3px solid #FFC53D; border-radius: 29px; min-height: 52px;
    padding: 0 32px;
}
QPushButton[role="next"]:hover { background: #FFD067; border-color: #FFD067; }
QPushButton[role="next"]:pressed { background: #EDB02A; border-color: #EDB02A; }
QPushButton[role="next"]:focus { border-color: #10263B; }
QPushButton[role="other"] {
    border: 2px solid #10263B; border-radius: 23px; min-height: 42px;
    padding: 0 24px;
}
QPushButton[role="other"]:hover { background: #FFFFFF; }
QPushButton[role="other"]:focus { background: #FFFFFF; }
QWidget#blue QPushButton[role="other"] { color: #FFFFFF; border-color: #C4D6E6; }
QWidget#blue QPushButton[role="other"]:hover,
QWidget#blue QPushButton[role="other"]:focus { background: #1C4F80; }
QPushButton[role="quiet"] {
    font-size: 17px; padding: 4px 6px; border: 2px solid transparent;
}
QPushButton[role="quiet"]:hover { text-decoration: underline; }
QPushButton[role="link"] {
    background: transparent; border: 2px solid transparent; border-radius: 6px;
    padding: 0 6px 4px 6px; font-size: 16px; color: #10263B;
    text-decoration: underline;
}
QPushButton[role="link"]:focus { border-color: #10263B; }
QPushButton[role="quiet"]:focus { border-color: #10263B; }
QLineEdit, QComboBox {
    font-size: 17px; min-height: 38px; padding: 0 10px; background: #FFFFFF;
    border: 1px solid #8CA0B2;
}
QLineEdit:focus, QComboBox:focus { border: 2px solid #123C65; }
QComboBox::drop-down { border: none; width: 34px; }
QComboBox::down-arrow { image: url(PICTURES/arrow.png); width: 14px; height: 9px; }
QComboBox QAbstractItemView { background: #FFFFFF; font-size: 17px; }
QCheckBox { font-size: 17px; spacing: 12px; }
QCheckBox::indicator {
    width: 20px; height: 20px; border: 2px solid #10263B; background: #FFFFFF;
}
QCheckBox::indicator:checked { image: url(PICTURES/check.png); }
QCheckBox::indicator:focus { border-color: #123C65; background: #FFF3D4; }
"""


# ---------------------------------------------------------------------------
# Words
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Words:
    """What a phone or camera is called in a sentence."""
    the: str        # das iPhone
    on: str         # auf dem iPhone
    your: str       # dein iPhone


def words(kind: str) -> Words:
    if kind == "camera":
        return Words("die Kamera", "auf der Kamera", "deine Kamera")
    name = "Handy" if devices.WINDOWS else "iPhone"
    return Words(f"das {name}", f"auf dem {name}", f"dein {name}")


def computer() -> str:
    return "PC" if devices.WINDOWS else "Mac"


def capital(text: str) -> str:
    return text[:1].upper() + text[1:]


# ---------------------------------------------------------------------------
# Settings, log, small helpers
# ---------------------------------------------------------------------------

def personal_folder(name: str) -> Path:
    """Where this computer keeps "Pictures" or "Downloads"."""
    return windows.known_folder(name) if os.name == "nt" else Path.home() / name


def data_folder() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "FolderBuddy"
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", Path.home())) / "FolderBuddy"
    return Path.home() / ".config" / "folderbuddy"


def log_folder() -> Path:
    return (Path.home() / "Library" / "Logs" / "FolderBuddy"
            if sys.platform == "darwin" else data_folder())


def defaults() -> dict:
    return {
        "dest": str(personal_folder("Pictures") / "Fotos"),
        "year_suffix": "",
        "month_style": "german",
        "copy": True,       # photos in folders stay where they are
        "drive": "",        # Windows only, see system_windows.py
    }


def load_settings() -> dict:
    settings = defaults()
    path = data_folder() / "folderbuddy.ini"
    if path.exists():
        saved = fb.load_settings(path)
        settings.update({k: saved[k] for k in settings if k != "dest" or saved[k]})
    if not Path(settings["dest"]).expanduser().is_absolute():
        settings["dest"] = defaults()["dest"]
    if os.name == "nt":
        windows.expect(Path(settings["dest"]), settings["drive"])
    return settings


def save_settings(settings: dict) -> None:
    if os.name == "nt" and windows.is_connected(Path(Path(settings["dest"]).anchor)):
        settings["drive"] = windows.remember(Path(settings["dest"]))
    data_folder().mkdir(parents=True, exist_ok=True)
    fb.save_settings(settings, data_folder() / "folderbuddy.ini")


def is_set_up() -> bool:
    """Has anybody said yet where the photos should go?"""
    return (data_folder() / "folderbuddy.ini").is_file()


def load_choices() -> dict:
    """What somebody has picked on the way, e.g. {"albums": {"WhatsApp": False}}.
    Nothing to configure, just what is offered first the next time."""
    try:
        choices = json.loads((data_folder() / "choices.json").read_text("utf-8"))
        return choices if isinstance(choices, dict) else {}
    except (OSError, ValueError):
        return {}


def save_choices(**changes) -> None:
    try:
        data_folder().mkdir(parents=True, exist_ok=True)
        (data_folder() / "choices.json").write_text(
            json.dumps(load_choices() | changes, ensure_ascii=False), "utf-8")
    except OSError as e:
        log.warning("Kann mir die Auswahl nicht merken: %s", e)


def known_doubles() -> list[tuple[str, int]]:
    """See sources.check()."""
    return [(name, size) for name, size in load_choices().get("doubles", [])]


def in_use_file() -> Path:
    """Holds the path of the photo folder once photos have been put there."""
    return data_folder() / "in-use.txt"


def was_in_use(dest: Path) -> bool:
    try:
        return in_use_file().read_text(encoding="utf-8") == str(dest)
    except OSError:
        return False


def set_in_use(dest: Path | None) -> None:
    try:
        data_folder().mkdir(parents=True, exist_ok=True)
        in_use_file().write_text(str(dest or ""), encoding="utf-8")
    except OSError as e:
        log.warning("Kann mir den Ordner nicht merken: %s", e)


def renamed(dest: Path) -> Path | None:
    """The photo folder under its new name. In Finder it's enough to press
    Return and type something, so this happens to people."""
    found = [folder for folder in dest.parent.iterdir()
             if not folder.name.startswith(".")
             and folder.suffix.lower() not in fb.SKIPPED_FOLDERS
             and os.path.isfile(folder / fb.DEFAULT_CACHE_NAME)]
    return found[0] if len(found) == 1 else None


def style_in(dest: Path) -> dict:
    """How the photos in there have been sorted so far. Whoever has 2025_Mama/March
    doesn't want 2026/01_Januar next to it."""
    suffixes, styles = Counter(), Counter()
    names = {fb.month_folder_name(month, style): style for month in range(1, 13)
             for style in fb.MONTH_STYLES}      # "March", "03_March" or "03_März"
    try:
        for year in dest.iterdir():
            match = re.fullmatch(r"(?:19|20)\d\d(?:_(.+))?", year.name)
            months = [names[folder.name] for folder in year.iterdir()
                      if folder.name in names] if match and year.is_dir() else []
            if months:
                suffixes[match[1] or ""] += 1
                styles.update(months)
    except OSError as e:
        log.info("Kann nicht nachsehen, wie %s sortiert ist: %s", dest, e)
    return ({"year_suffix": suffixes.most_common(1)[0][0],
             "month_style": styles.most_common(1)[0][0]} if styles else {})


def start_logging() -> None:
    log_folder().mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        log_folder() / "folderbuddy.log", maxBytes=500_000, backupCount=2,
        encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    sys.excepthook = lambda *exc: log.critical("Unerwarteter Fehler", exc_info=exc)


def german_name(folder: str) -> str:
    """What Finder and Explorer call the standard folders."""
    return {"Pictures": "Bilder", "Documents": "Dokumente", "Movies": "Filme",
            "Desktop": "Desktop" if devices.WINDOWS else "Schreibtisch"
            }.get(folder, folder)


def drive_of(path: Path) -> Path | None:
    """/Volumes/Backup for everything on an external drive, otherwise None. On
    Windows it's something like E:\\."""
    if os.name == "nt":
        return windows.drive_of(path)
    parts = path.parts
    if sys.platform == "darwin" and len(parts) > 2 and parts[1] == "Volumes":
        drive = Path(*parts[:3])
        if not drive.is_symlink():      # "Macintosh HD" is a link to /
            return drive
    return None


def drive_name(drive: Path) -> str:
    return windows.name_of(drive) if os.name == "nt" else drive.name


def is_connected(drive: Path) -> bool:
    """The folder alone doesn't mean anything: macOS creates it a moment before
    the drive is ready, and sometimes leaves it behind."""
    if os.name == "nt":
        return windows.is_connected(drive)
    return os.path.ismount(drive)


def is_read_only(drive: Path) -> bool:
    """Macs can read drives with the Windows format NTFS, but not write to them."""
    if os.name == "nt":
        return windows.is_read_only(drive)
    try:
        return bool(os.statvfs(drive).f_flag & os.ST_RDONLY)
    except OSError:
        return False


def may_write(folder: Path) -> bool:
    return windows.may_write(folder) if os.name == "nt" else os.access(folder, os.W_OK)


class StillInUse(Exception):
    """The drive can't be ejected because some program has a file open."""


def eject(drive: Path) -> None:
    """Finish writing and let go of the drive, like "Auswerfen" in Finder."""
    for pause in (1, 2, 3, 0):
        if not is_connected(drive):
            return
        try:
            if os.name == "nt":
                windows.eject(drive)
                windows.wait_until_gone(drive)
                return
            result = subprocess.run(["/usr/sbin/diskutil", "eject", str(drive)],
                                    capture_output=True, text=True, timeout=120)
            if result.returncode == 0:
                return
            problem = (result.stdout + result.stderr).strip()
        except subprocess.TimeoutExpired as e:
            raise StillInUse from e
        except OSError as e:
            problem = str(e)
        # Often it's just the system having a look at the new files.
        log.warning("Auswerfen: %s", problem)
        time.sleep(pause)
    raise StillInUse


def camera_cards(not_this: Path | None) -> list[Path]:
    """Memory cards from a camera, for example E:\\. The app for the Mac doesn't
    offer them. FOLDERBUDDY_FAKE_CARD is a folder that stands in for one."""
    fake = os.environ.get("FOLDERBUDDY_FAKE_CARD")
    if fake:
        return [Path(fake)] if os.path.isdir(fake) else []
    return windows.cards(not_this) if os.name == "nt" else []


def readable(path: Path) -> str:
    """Bilder › Fotos instead of /Users/anna/Pictures/Fotos."""
    drive = drive_of(path)
    if drive:
        parts = [drive_name(drive), *path.relative_to(drive).parts]
    else:
        try:
            parts = list(path.relative_to(Path.home()).parts)
        except ValueError:
            return str(path)
        if parts:
            parts[0] = german_name(parts[0])
    return " › ".join(parts) or str(path)


def number(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def amount(photos: int, videos: int, new: bool = False) -> str:
    """57 neue Fotos und 3 Videos"""
    parts = []
    if photos:
        adjective = ("neues " if photos == 1 else "neue ") if new else ""
        parts.append(f"{number(photos)} {adjective}{'Foto' if photos == 1 else 'Fotos'}")
    if videos:
        adjective = (("neues " if videos == 1 else "neue ")
                     if new and not photos else "")
        parts.append(f"{number(videos)} {adjective}{'Video' if videos == 1 else 'Videos'}")
    return " und ".join(parts) or "Keine neuen Fotos"


def gigabytes(n: int) -> str:
    return f"{n / 1e9:.0f} GB" if n >= 9.5e9 else f"{n / 1e9:.1f} GB".replace(".", ",")


def day(when: datetime) -> str:
    today = datetime.now().date()
    if when.date() == today:
        return "heute"
    if when.date() == today - timedelta(days=1):
        return "gestern"
    year = f" {when.year}" if when.year != today.year else ""
    return f"am {when.day}. {fb.GERMAN_MONTHS[when.month - 1]}{year}"


def picture(name: str) -> QPixmap:
    pixmap = QPixmap(str(fb.APP_DIR / "pictures" / name))
    pixmap.setDevicePixelRatio(3)
    return pixmap


def preview(path: Path, size: int = 200) -> QImage | None:
    """A small version of a photo, turned the right way up. macOS can read HEIC,
    Windows sometimes; it has pictures of videos, too."""
    image = None
    if sources.is_raw(path.name):
        image = _raw_preview(path, size)
    elif not sources.is_video(path.name):
        image = _small(QImageReader(str(path)), size)
    if image is None and os.name == "nt" and (found := windows.thumbnail(path, 2 * size)):
        pixels, width, height = found
        image = QImage(pixels, width, height, QImage.Format.Format_RGB32).copy()
    return image


def _small(reader: QImageReader, size: int, upright: bool = True) -> QImage | None:
    reader.setAutoTransform(upright)
    full = reader.size()
    if not full.isValid():
        return None
    reader.setScaledSize(full.scaled(size * 2, size * 2,
                                     Qt.AspectRatioMode.KeepAspectRatioByExpanding))
    image = reader.read()
    return None if image.isNull() else image


def _raw_preview(path: Path, size: int) -> QImage | None:
    """Raw files contain a JPEG for the display of the camera."""
    try:
        jpeg, turned = _jpeg_in_raw(path)
    except (OSError, struct.error):
        return None
    if not jpeg:
        return None
    data = QByteArray(jpeg)
    buffer = QBuffer(data)
    buffer.open(QBuffer.OpenModeFlag.ReadOnly)
    image = _small(QImageReader(buffer), size, upright=False)
    angle = {3: 180, 6: 90, 8: 270}.get(turned)
    if image is None or angle is None:
        return image
    return image.transformed(QTransform().rotate(angle))


def _jpeg_in_raw(path: Path) -> tuple[bytes, int]:
    """(the biggest JPEG in a raw file, how the camera was held). Most raw formats
    are TIFF files: a chain of tables, each with an address of the next one."""
    with open(path, "rb") as f:
        head = f.read(8)
        order = {b"II*\0": "<", b"MM\0*": ">"}.get(head[:4])
        if order is None:
            return b"", 1
        tables, seen = [struct.unpack(order + "I", head[4:])[0]], 0
        start = length = 0
        turned = 1
        while tables and seen < 10:
            f.seek(tables.pop(0))
            count, = struct.unpack(order + "H", f.read(2))
            entries = f.read(12 * count + 4)
            values = {}
            for i in range(count):
                tag, kind, n, value = struct.unpack_from(order + "HHI4s", entries, 12 * i)
                values[tag] = (n, struct.unpack(order + ("Hxx" if kind == 3 else "I"),
                                                value)[0])
            if not seen:
                turned = values.get(0x0112, (1, 1))[1]          # Orientation
            seen += 1
            where, how_much = (values.get(tag, (1, 0))[1] for tag in (0x0201, 0x0202))
            if length < how_much < 30_000_000:                  # a JPEG
                start, length = where, how_much
            if 0x014A in values:                                # more tables
                n, value = values[0x014A]
                if n == 1:
                    tables.append(value)
                elif n < 10:
                    f.seek(value)
                    tables += struct.unpack(f"{order}{n}I", f.read(4 * n))
            tables += [x for x in struct.unpack_from(order + "I", entries, 12 * count) if x]
        f.seek(start)
        return f.read(length), turned


def previews_from(source: sources.Source, items: list[sources.Item],
                  count: int, size: int = 200) -> list[QImage]:
    """Previews of the first photos in a folder or ZIP file. Photos on a phone
    would have to come over the cable first, so there are none for those."""
    found: list[QImage] = []
    if source.is_device:
        return found
    with tempfile.TemporaryDirectory(prefix="FolderBuddy-") as tmp:
        for i, item in enumerate(items[:4 * count]):
            if len(found) == count:
                break
            path = item.ref
            if sources.is_video(item.name) or item.size > 50_000_000 and not (
                    isinstance(path, Path) and sources.is_raw(item.name)):
                continue
            if not isinstance(path, Path):
                folder = Path(tmp, str(i))
                folder.mkdir()
                path = source.fetch(item, folder)[0]
            image = preview(path, size)
            if image is not None:
                found.append(image)
    return found


def calm() -> bool:
    """Has "Bewegung reduzieren" been switched on in the system settings?"""
    if os.name == "nt":
        return windows.wants_calm()
    if sys.platform != "darwin":
        return False
    try:
        from AppKit import NSWorkspace
        return bool(NSWorkspace.sharedWorkspace()
                    .accessibilityDisplayShouldReduceMotion())
    except Exception:
        return False


class Background(QObject):
    """Runs work in a thread and brings the result back to the window's thread."""

    _call = Signal(object)

    def __init__(self):
        super().__init__()
        self._call.connect(self._run, Qt.ConnectionType.QueuedConnection)

    @Slot(object)
    def _run(self, function: Callable[[], None]) -> None:
        function()

    def call(self, function: Callable[[], None]) -> None:
        """Run a function in the window's thread. May be called from anywhere."""
        try:
            self._call.emit(function)
        except RuntimeError:
            pass  # the window is gone already

    def start(self, work: Callable[[], object], done: Callable[[object], None],
              failed: Callable[[Exception], None]) -> None:
        def body() -> None:
            try:
                result = work()
            except Exception as e:
                if not isinstance(e, fb.Cancelled):
                    log.info("Abgebrochen mit %s", type(e).__name__, exc_info=True)
                self.call(lambda e=e: failed(e))
            else:
                self.call(lambda: done(result))
        threading.Thread(target=body, daemon=True).start()


# ---------------------------------------------------------------------------
# Building blocks
# ---------------------------------------------------------------------------

def label(role: str, text: str = "") -> QLabel:
    widget = QLabel()
    widget.setProperty("role", role)
    widget.setWordWrap(True)
    widget.setTextFormat(Qt.TextFormat.RichText)
    set_text(widget, text)
    return widget


def set_text(widget: QLabel, text: str) -> None:
    height = 100 if widget.property("role") == "title" else 112
    paragraphs = "".join(
        f'<p style="line-height:{height}%; margin:0 0 {0 if last else 10}px 0">{part}</p>'
        for part, last in _with_last(html.escape(text, quote=False).split("\n")))
    widget.setText(paragraphs if text else "")
    widget.setAccessibleName(text)
    if widget.parentWidget() is not None or not text:
        # Without a parent, showing it would open a tiny window.
        widget.setVisible(bool(text))


def keep_place(widget: QWidget) -> QWidget:
    """Hiding this widget must not move the others."""
    policy = widget.sizePolicy()
    policy.setRetainSizeWhenHidden(True)
    widget.setSizePolicy(policy)
    return widget


def _with_last(parts: list[str]):
    return [(p, i == len(parts) - 1) for i, p in enumerate(parts)]


def button(role: str, text: str = "", action: Callable[[], None] | None = None
           ) -> QPushButton:
    widget = QPushButton(text)
    widget.setProperty("role", role)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    widget.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
    if action is not None:
        widget.clicked.connect(lambda: action())
    return widget


def paper_shadow(painter: QPainter, rect: QRectF, lifted: bool = False) -> None:
    """Prints lie on the table: a tight shadow, a little wider when lifted."""
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    steps = 7 if lifted else 4
    for i in range(steps, 0, -1):
        painter.setBrush(QColor(16, 38, 59, 13))
        painter.drawRect(rect.adjusted(-i * .5, 0, i * .5, i * 1.5 + 1))
    painter.restore()


def draw_check(painter: QPainter, center: QPointF, size: float, color: QColor) -> None:
    painter.save()
    painter.setPen(QPen(color, size * .16, Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    path = QPainterPath(center + QPointF(-.26, .02) * size)
    path.lineTo(center + QPointF(-.06, .22) * size)
    path.lineTo(center + QPointF(.28, -.20) * size)
    painter.drawPath(path)
    painter.restore()


class PrintButton(QAbstractButton):
    """A blue print with a caption: one of the choices on the first screen."""

    def __init__(self, image: str, title: str, text: str, action: Callable[[], None],
                 width: int = 392):
        super().__init__()
        self.wanted_size = QSize(width, 362)
        self.image = picture(image)
        self.title, self.text_below, self.note = title, text, ""
        self.setText(title)
        self.setAccessibleName(f"{title}. {text}")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.clicked.connect(lambda: action())

    def sizeHint(self) -> QSize:
        return self.wanted_size

    def set_note(self, note: str) -> None:
        """A yellow label on the print, e.g. when the phone is plugged in."""
        if note != self.note:
            self.note = note
            self.setAccessibleName(f"{self.title}. {note or self.text_below}")
            self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing
                         | QPainter.RenderHint.SmoothPixmapTransform)
        sheet = QRectF(8, 6, self.width() - 16, self.height() - 22)
        if self.isDown():
            sheet.translate(0, 1.5)
        paper_shadow(p, sheet, lifted=self.underMouse() and not self.isDown())
        p.fillRect(sheet, WHITE)
        width = sheet.width() - 12
        height = width * self.image.height() / self.image.width()
        p.drawPixmap(QRectF(sheet.x() + 6, sheet.y() + 6, width, height),
                     self.image, QRectF(self.image.rect()))
        x = sheet.x() + 20
        y = sheet.y() + height + 18
        # In one line: Windows draws letters a little wider than a Mac.
        room, one_line = sheet.right() - x, Qt.TextFlag.TextSingleLine
        font = QFont(self.font())
        font.setPixelSize(24)
        font.setBold(True)
        p.setFont(font)
        p.setPen(INK)
        p.drawText(QRectF(x, y, room, 32), one_line, self.title)
        font.setPixelSize(17)
        font.setBold(False)
        p.setFont(font)
        if self.note:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(YELLOW)
            text_width = p.fontMetrics().horizontalAdvance(self.note)
            tag = QRectF(x - 2, y + 35, text_width + 26, 30)
            p.drawRoundedRect(tag, 15, 15)
            p.setPen(INK)
            p.drawText(tag, Qt.AlignmentFlag.AlignCenter, self.note)
        else:
            p.setPen(FADED)
            p.drawText(QRectF(x, y + 38, room, 28), one_line, self.text_below)
        if self.hasFocus():
            p.setPen(QPen(INK, 3))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(sheet.adjusted(1.5, 1.5, -1.5, -1.5))


class Print(QWidget):
    """A picture on white paper, or a small fan of the photos just transferred."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(330, 410)
        self.image: QPixmap | None = None
        self.photos: list[QPixmap] = []

    def show_picture(self, name: str) -> None:
        self.image, self.photos = picture(name), []
        self.update()

    def show_photos(self, photos: list[QPixmap]) -> None:
        self.photos = photos[-3:]
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing
                         | QPainter.RenderHint.SmoothPixmapTransform)
        if self.photos:
            places = {1: [(165, 200, -3)], 2: [(128, 140, -6), (200, 270, 4)],
                      3: [(112, 116, -7), (212, 196, 5), (132, 296, -2)]}
            size = 262 if len(self.photos) == 1 else 190
            for pixmap, (x, y, angle) in zip(self.photos, places[len(self.photos)]):
                draw_print(p, pixmap, x, y, size, angle)
        elif self.image is not None:
            size = self.image.deviceIndependentSize()
            sheet = QRectF(5, 5, size.width() + 14, size.height() + 14)
            paper_shadow(p, sheet)
            p.fillRect(sheet, WHITE)
            p.drawPixmap(QPointF(sheet.x() + 7, sheet.y() + 7), self.image)


def draw_print(p: QPainter, pixmap: QPixmap, x: float, y: float, size: float,
               angle: float, scale: float = 1.0) -> None:
    """A square print with a white border, lying at an angle."""
    p.save()
    p.translate(x, y)
    p.rotate(angle)
    p.scale(scale, scale)
    border = size * .055
    sheet = QRectF(-size / 2, -size / 2, size, size * 1.07)
    paper_shadow(p, sheet)
    p.fillRect(sheet, WHITE)
    side = min(pixmap.width(), pixmap.height())
    crop = QRectF((pixmap.width() - side) / 2, (pixmap.height() - side) / 2, side, side)
    p.drawPixmap(sheet.adjusted(border, border, -border, -border - size * .07),
                 pixmap, crop)
    p.restore()


class PhotoTable(QWidget):
    """The photos land here one after the other while they are transferred."""

    SLOTS = [(.50, .47, -2), (.24, .53, 5), (.77, .50, -6), (.38, .55, 3),
             (.63, .45, 6), (.12, .44, -5), (.89, .56, 4)]

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(250)
        self.prints: list[tuple[QPixmap, float, float, float]] = []
        self.landing = QVariantAnimation(self)
        self.landing.setStartValue(0.0)
        self.landing.setEndValue(1.0)
        self.landing.setDuration(0 if calm() else 260)
        self.landing.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.landing.valueChanged.connect(lambda _v: self.update())

    def clear(self) -> None:
        self.prints = []
        self.update()

    def add(self, pixmap: QPixmap) -> None:
        x, y, angle = self.SLOTS[len(self.prints) % len(self.SLOTS)]
        self.prints.append((pixmap, x + random.uniform(-.015, .015), y,
                            angle + random.uniform(-1.5, 1.5)))
        if len(self.prints) > 3 * len(self.SLOTS):  # long covered by others
            del self.prints[:len(self.SLOTS)]
        self.landing.stop()
        self.landing.start()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing
                         | QPainter.RenderHint.SmoothPixmapTransform)
        size = min(212, self.height() * .84)
        for i, (pixmap, x, y, angle) in enumerate(self.prints):
            t = 1.0
            if i == len(self.prints) - 1:
                t = float(self.landing.currentValue() or 0.0)
                if self.landing.state() != QVariantAnimation.State.Running:
                    t = 1.0
            p.setOpacity(min(1.0, .25 + t))
            draw_print(p, pixmap, 60 + x * (self.width() - 120), y * self.height(),
                       size, angle, 1.16 - .16 * t)


class Bar(QWidget):
    """Progress: a yellow line. Value 0..1, or None for "somewhere"."""

    def __init__(self, on_blue: bool = False):
        super().__init__()
        self.setFixedHeight(14)
        self.track = QColor("#2B5C8C") if on_blue else QColor("#BFCEDA")
        self.value: float | None = 0.0
        self.position = 0.0
        self.timer = QTimer(self, interval=33)
        self.timer.timeout.connect(self._move)

    def set_value(self, value: float | None) -> None:
        self.value = value
        if value is None and not self.timer.isActive():
            self.timer.start()
        elif value is not None:
            self.timer.stop()
        self.update()

    def _move(self) -> None:
        self.position = (self.position + .012) % 1.3
        if self.isVisible():
            self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        full = QRectF(self.rect())
        outline = QPainterPath()
        outline.addRoundedRect(full, 7, 7)
        p.setClipPath(outline)
        p.fillRect(full, self.track)
        p.setBrush(YELLOW)
        if self.value is None:
            start = (self.position - .3) * full.width()
            p.drawRoundedRect(QRectF(start, 0, full.width() * .3, 14), 7, 7)
        elif self.value > 0:
            p.drawRoundedRect(QRectF(0, 0, max(14, full.width() * self.value), 14), 7, 7)


class Steps(QWidget):
    """What to do to connect the phone. The yellow number is what's next."""

    def __init__(self, texts: list[str]):
        super().__init__()
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(18)
        grid.setColumnStretch(1, 1)
        self.marks = []
        for i, text in enumerate(texts):
            mark = StepMark(i + 1)
            words = label("text", text)
            grid.addWidget(mark, i, 0, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(words, i, 1, Qt.AlignmentFlag.AlignVCenter)
            self.marks.append(mark)

    def set_current(self, current: int) -> None:
        for i, mark in enumerate(self.marks):
            mark.state = "done" if i < current else "now" if i == current else "later"
            mark.update()


class StepMark(QWidget):
    def __init__(self, n: int):
        super().__init__()
        self.n, self.state = n, "later"
        self.setFixedSize(38, 38)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        circle = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        if self.state == "done":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(BLUE)
            p.drawEllipse(circle)
            draw_check(p, circle.center(), 32, WHITE)
            return
        p.setPen(QPen(INK if self.state == "now" else FADED, 2))
        p.setBrush(YELLOW if self.state == "now" else Qt.BrushStyle.NoBrush)
        p.drawEllipse(circle)
        font = QFont(self.font())
        font.setPixelSize(19)
        font.setBold(True)
        p.setFont(font)
        p.drawText(circle, Qt.AlignmentFlag.AlignCenter, str(self.n))


class AlbumChoice(QWidget):
    """Which albums of an Android phone? A box for each, in two columns."""

    def __init__(self, changed: Callable[[set[str]], None]):
        super().__init__()
        self.changed = changed
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 2, 0, 2)
        self.grid.setHorizontalSpacing(22)
        self.grid.setVerticalSpacing(9)
        self.boxes: list[QCheckBox] = []

    def show_albums(self, albums: list[tuple[str, bool]]) -> None:
        if [box.property("album") for box in self.boxes] != [name for name, _ in albums]:
            for box in self.boxes:
                self.grid.removeWidget(box)
                box.hide()
                box.deleteLater()
            self.boxes = [self._box(name) for name, _ in albums]
            for i, box in enumerate(self.boxes):
                self.grid.addWidget(box, i // 2, i % 2)
        for box, (_, ticked) in zip(self.boxes, albums):
            box.blockSignals(True)
            box.setChecked(ticked)
            box.blockSignals(False)
        self.setVisible(bool(albums))

    def _box(self, album: str) -> QCheckBox:
        box = QCheckBox()
        box.setProperty("album", album)
        box.setAccessibleName(album)
        box.ensurePolished()
        text = box.fontMetrics().elidedText(album, Qt.TextElideMode.ElideRight, 170)
        box.setText(text.replace("&", "&&"))
        box.toggled.connect(lambda _: self.changed(self.ticked()))
        return box

    def ticked(self) -> set[str]:
        return {box.property("album") for box in self.boxes if box.isChecked()}


class DownloadRow(QAbstractButton):
    """One folder or ZIP file from the Downloads folder."""

    def __init__(self, download: sources.Download, action: Callable[[], None],
                 is_next: bool = False):
        super().__init__()
        self.is_next = is_next  # the newest one gets the yellow mark
        self.photo: QPixmap | None = None
        check = download.check
        self.is_new = bool(check.new)
        self.subtitle = (f"{amount(check.photos, check.videos)}, "
                         f"{day(download.when)} geladen" if self.is_new
                         else "Alles schon übertragen")
        self.setFixedHeight(92)
        self.setText(download.title)
        self.setAccessibleName(f"{download.title}. {self.subtitle}")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.clicked.connect(lambda: action())

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing
                         | QPainter.RenderHint.SmoothPixmapTransform)
        sheet = QRectF(5, 3, self.width() - 10, self.height() - 14)
        paper_shadow(p, sheet, lifted=self.underMouse() and not self.isDown())
        p.fillRect(sheet, WHITE)
        square = QRectF(sheet.x() + 8, sheet.y() + 8, sheet.height() - 16,
                        sheet.height() - 16)
        if self.photo is not None:
            side = min(self.photo.width(), self.photo.height())
            crop = QRectF((self.photo.width() - side) / 2,
                          (self.photo.height() - side) / 2, side, side)
            p.drawPixmap(square, self.photo, crop)
        else:
            p.fillRect(square, BLUE)
        x = square.right() + 18
        right = 70
        font = QFont(self.font())
        font.setPixelSize(20)
        font.setBold(True)
        p.setFont(font)
        p.setPen(INK)
        room = sheet.right() - x - right
        title = p.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideMiddle,
                                           int(room))
        p.drawText(QRectF(x, sheet.y() + 12, room, 28), title)
        font.setPixelSize(17)
        font.setBold(False)
        p.setFont(font)
        p.setPen(FADED)
        p.drawText(QRectF(x, sheet.y() + 41, room, 26), self.subtitle)
        end = QPointF(sheet.right() - 34, sheet.center().y())
        if self.is_new:
            if self.is_next:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(YELLOW)
                p.drawEllipse(end, 21, 21)
                p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(INK, 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                          Qt.PenJoinStyle.RoundJoin))
            p.drawPolyline([end + QPointF(-4, -8), end + QPointF(4, 0),
                            end + QPointF(-4, 8)])
        else:
            draw_check(p, end, 34, BLUE)
        if self.hasFocus():
            p.setPen(QPen(INK, 3))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(sheet.adjusted(1.5, 1.5, -1.5, -1.5))


# ---------------------------------------------------------------------------
# Screens
# ---------------------------------------------------------------------------

class Screen(QWidget):
    """A page of the window. `next` is its yellow button, if it has one."""

    def __init__(self, on_blue: bool = False):
        super().__init__()
        self.setObjectName("blue" if on_blue else "table")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.next: QPushButton | None = None


class StartScreen(Screen):
    def __init__(self, app: "Window"):
        super().__init__()
        if devices.WINDOWS:
            width = 262
            self.phone = PrintButton("start_android.jpg", "Auf dem Handy",
                                     "Mit dem Kabel anschließen",
                                     lambda: app.show_device("phone"), width)
            self.camera = PrintButton("start_camera.jpg", "Auf der Kamera",
                                      "Speicherkarte oder Kabel",
                                      lambda: app.show_device("camera"), width)
            self.computer = PrintButton("start_pc.jpg", "Auf dem PC",
                                        "Zum Beispiel ein Download",
                                        app.show_downloads, width)
            prints = [self.phone, self.camera, self.computer]
        else:
            self.phone = PrintButton("start_phone.jpg", "Auf dem iPhone",
                                     "Mit dem Kabel an den Mac anschließen",
                                     lambda: app.show_device("phone"))
            self.computer = PrintButton("start_mac.jpg", "Schon auf dem Mac",
                                        "Zum Beispiel aus der iCloud geladen",
                                        app.show_downloads)
            prints = [self.phone, self.computer]
        self.where = label("small")
        self.where.setWordWrap(False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(40, 40, 40, 24)
        layout.setSpacing(0)
        title = label("title", "Wo sind deine neuen Fotos?")
        title.setContentsMargins(8, 0, 0, 0)
        layout.addWidget(title)
        layout.addSpacing(24)
        row = QHBoxLayout()
        row.setSpacing(14 if len(prints) == 2 else 5)
        for choice in prints:
            row.addWidget(choice)
        layout.addLayout(row)
        layout.addStretch(1)
        # Right next to the folder: whoever picked the wrong one has to find the
        # way back without knowing where the settings are.
        self.change = button("link", "Ändern", app.change_destination)
        bottom = QHBoxLayout()
        bottom.setContentsMargins(8, 0, 0, 0)
        bottom.setSpacing(4)
        bottom.addWidget(self.where)
        bottom.addWidget(self.change)
        bottom.addStretch(1)
        bottom.addWidget(button("quiet", "Einstellungen", app.show_settings))
        layout.addLayout(bottom)

    def show_destination(self, text: str) -> None:
        self.where.ensurePolished()
        text = self.where.fontMetrics().elidedText(
            text, Qt.TextElideMode.ElideMiddle, 560)
        if text != self.where.accessibleName():
            set_text(self.where, text)


def about_destination(dest: Path) -> str:
    drive = drive_of(dest)
    if drive and not is_connected(drive):
        return f"Die Festplatte „{drive_name(drive)}“ ist gerade nicht angeschlossen."
    return f"Deine Fotos kommen nach: {readable(dest)}"


class SideBySide(Screen):
    """A print on the left, words on the right, buttons at the bottom right.
    The yellow button sits in the same place on every one of these screens."""

    def __init__(self, app: "Window"):
        super().__init__()
        self.back = keep_place(button("quiet", "‹ Zurück", app.go_back))
        self.print = Print()
        self.title = label("title")
        self.body = QVBoxLayout()
        self.body.setSpacing(14)
        self.next = keep_place(button("next"))
        self.other = keep_place(button("other"))

        grid = QGridLayout(self)
        grid.setContentsMargins(40, 22, 48, 34)
        grid.setHorizontalSpacing(38)
        grid.setVerticalSpacing(14)
        grid.addWidget(self.back, 0, 0, 1, 2, Qt.AlignmentFlag.AlignLeft)
        grid.addWidget(self.print, 1, 0, Qt.AlignmentFlag.AlignTop)
        right = QVBoxLayout()
        right.setSpacing(0)
        right.setContentsMargins(0, 6, 0, 0)
        right.addWidget(self.title)
        right.addSpacing(18)
        right.addLayout(self.body)
        right.addStretch(1)
        right.addWidget(self.next, 0, Qt.AlignmentFlag.AlignLeft)
        right.addSpacing(14)
        right.addWidget(self.other, 0, Qt.AlignmentFlag.AlignLeft)
        grid.addLayout(right, 1, 1)
        grid.setColumnStretch(1, 1)
        grid.setRowStretch(1, 1)


class DeviceScreen(SideBySide):
    """How to connect the phone or camera, and then how far reading it is."""

    PICTURES = ("plug_in.jpg", "plugged_in.jpg")
    STEPS = ["Kabel ins iPhone und in den Mac stecken",
             "iPhone entsperren",
             "Fragt das iPhone, ob du diesem Computer vertraust: "
             "auf „Vertrauen“ tippen"]
    CONNECT, FOUND, UNLOCK = ("Schließ dein iPhone an", "iPhone gefunden",
                              "Entsperr jetzt dein iPhone")
    READING = "Das iPhone wird gelesen"
    HINT = "Fragt der Mac, ob sich das Zubehör verbinden darf, klick auf „Erlauben“."
    TROUBLE = ("Tut sich nichts? Zieh das Kabel ab und steck es noch einmal ein, "
               "während das iPhone entsperrt ist.")
    CABLE = ("\nManche Kabel können nur laden. Nimm am besten das, das beim iPhone "
             "dabei war.")

    def __init__(self, app: "Window"):
        super().__init__(app)
        self.steps = Steps(self.STEPS)
        self.reading = label("text", "Bei vielen Fotos dauert das ein paar Minuten.")
        self.bar = Bar()
        self.hint = label("small")
        self.body.addWidget(self.steps)
        self.body.addWidget(self.reading)
        self.body.addWidget(self.bar)
        self.body.addSpacing(6)
        self.body.addWidget(self.hint)
        self.next.hide()
        self.other.hide()
        self.next = None
        self.patience = QTimer(self, interval=35_000, singleShot=True)
        self.patience.timeout.connect(self._explain)
        self.state = devices.NONE

    def update_from(self, device: devices.Device) -> None:
        self.state = device.state
        reading = device.state in (devices.READING, devices.READY)
        found = device.state != devices.NONE
        self.print.show_picture(self.PICTURES[found])
        self.steps.setVisible(not reading)
        self.reading.setVisible(reading)
        self.bar.setVisible(reading)
        if reading and not devices.WINDOWS:
            self.patience.stop()    # a Mac may keep quiet about it for minutes
        else:
            self.patience.start()   # from the beginning, now that something happens
        if reading:
            set_text(self.title, self.READING)
            set_text(self.hint, "")
            self.bar.set_value(device.percent / 100 if 0 < device.percent < 100 else None)
            return
        self.bar.set_value(0.0)
        set_text(self.title, self.UNLOCK if self.state == devices.LOCKED
                 else self.FOUND if found else self.CONNECT)
        self.steps.set_current(1 if found else 0)
        set_text(self.hint, self.HINT)

    def _explain(self) -> None:
        set_text(self.hint, self.TROUBLE
                 + (self.CABLE if self.state in (devices.NONE, devices.CONNECTED) else ""))


class AndroidScreen(DeviceScreen):
    PICTURES = ("plug_in_android.jpg", "plugged_in_android.jpg")
    STEPS = ["Kabel ins Handy und in den PC stecken",
             "Handy entsperren",
             "Von oben nach unten wischen, auf die Meldung zu USB tippen und "
             "„Dateiübertragung“ auswählen"]
    CONNECT, FOUND, UNLOCK = ("Schließ dein Handy an", "Handy gefunden",
                              "Gib jetzt dein Handy frei")
    READING = "Das Handy wird gelesen"
    HINT = ("Fragt das Handy, ob der PC auf die Daten zugreifen darf, tipp auf "
            "„Zulassen“.")
    TROUBLE = ("Tut sich nichts? Zieh das Kabel ab und steck es noch einmal ein, "
               "während das Handy entsperrt ist.")
    CABLE = ("\nManche Kabel können nur laden. Nimm am besten das, das beim Handy "
             "dabei war.")


class CameraScreen(DeviceScreen):
    PICTURES = ("camera.jpg", "camera.jpg")
    STEPS = ["Speicherkarte in den PC stecken. Oder die Kamera mit dem Kabel "
             "anschließen und einschalten",
             "Fragt die Kamera nach der USB-Verbindung: „Massenspeicher“ (MSC) oder "
             "„MTP“ auswählen"]
    CONNECT, FOUND, UNLOCK = ("Karte oder Kamera anschließen", "Kamera gefunden",
                              "Kamera gefunden")
    READING = "Die Kamera wird gelesen"
    HINT = "Auf der Karte wird nichts gelöscht und nichts verändert."
    TROUBLE = ("Tut sich nichts? Schalte die Kamera aus und wieder ein. Am "
               "einfachsten geht es mit der Speicherkarte direkt im PC.")
    CABLE = ""


class MessageScreen(SideBySide):
    """Says one thing and offers the next step."""

    def __init__(self, app: "Window"):
        super().__init__(app)
        self.text = label("text")
        self.albums = AlbumChoice(app.choose_albums)
        self.bar = Bar()
        self.small = label("small")
        self.body.addWidget(self.text)
        self.body.addWidget(self.albums)
        self.body.addWidget(self.bar)
        self.body.addWidget(self.small)
        self._actions: list[Callable[[], None]] = [lambda: None, lambda: None]
        self.next.clicked.connect(lambda: self._actions[0]())
        self.other.clicked.connect(lambda: self._actions[1]())
        self.yellow = self.next

    def say(self, title: str, text: str = "", *, small: str = "",
            image: str = "leaf.jpg", photos: list[QPixmap] | None = None,
            albums: list[tuple[str, bool]] = [],
            busy: bool = False, back: bool = True,
            next: tuple[str, Callable[[], None]] | None = None,
            other: tuple[str, Callable[[], None]] | None = None) -> None:
        set_text(self.title, title)
        set_text(self.text, text)
        set_text(self.small, small)
        self.albums.show_albums(albums)
        self.bar.setVisible(busy)
        self.bar.set_value(None if busy else 0.0)
        self.back.setVisible(back)
        if photos:
            self.print.show_photos(photos)
        else:
            self.print.show_picture(image)
        for i, (widget, choice) in enumerate(((self.yellow, next), (self.other, other))):
            widget.setVisible(choice is not None)
            if choice is not None:
                widget.setText(choice[0])
                self._actions[i] = choice[1]
        self.next = self.yellow if next else None


class DownloadsScreen(Screen):
    DROP_HERE = "Du kannst einen Ordner auch einfach hier ins Fenster ziehen."
    STILL_LOADING = "Ein Download läuft noch, der fehlt hier."

    def __init__(self, app: "Window"):
        super().__init__()
        self.app = app
        layout = QVBoxLayout(self)
        layout.setContentsMargins(40, 22, 48, 34)
        layout.setSpacing(0)
        layout.addWidget(button("quiet", "‹ Zurück", app.show_start))
        layout.addSpacing(14)
        title = label("title", "Welche Fotos möchtest du übertragen?")
        title.setContentsMargins(8, 0, 0, 0)
        layout.addWidget(title)
        layout.addSpacing(18)
        self.rows = QVBoxLayout()
        self.rows.setSpacing(4)
        layout.addLayout(self.rows)
        layout.addStretch(1)
        bottom = QHBoxLayout()
        bottom.setContentsMargins(8, 0, 0, 0)
        bottom.setSpacing(18)
        bottom.addWidget(button("other", "Anderen Ordner auswählen", app.pick_folder))
        self.hint = label("small", self.DROP_HERE)
        bottom.addWidget(self.hint, 1)
        layout.addLayout(bottom)

    def show_downloads(self, downloads: list[sources.Download]) -> None:
        while self.rows.count():
            self.rows.takeAt(0).widget().deleteLater()
        for i, download in enumerate(downloads[:4]):
            row = DownloadRow(download, lambda d=download: self.app.choose_download(d),
                              is_next=i == 0 and bool(download.check.new))
            self.rows.addWidget(row)
            self.app.load_first_photo(download, row)


class TransferScreen(Screen):
    def __init__(self, app: "Window"):
        super().__init__(on_blue=True)
        self.title = label("title")
        self.table = PhotoTable()
        self.bar = Bar(on_blue=True)
        self.hint = label("small")
        self.stop = button("other", "Abbrechen", app.cancel_transfer)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(48, 40, 48, 34)
        layout.setSpacing(0)
        layout.addWidget(self.title)
        layout.addSpacing(14)
        layout.addWidget(self.table, 1)
        layout.addSpacing(14)
        layout.addWidget(self.bar)
        layout.addSpacing(18)
        bottom = QHBoxLayout()
        bottom.setSpacing(24)
        bottom.addWidget(self.hint, 1)
        bottom.addWidget(self.stop)
        layout.addLayout(bottom)


def pick_destination(window: QWidget, now: Path) -> Path | None:
    """Let somebody choose the folder for the photos. None if they don't, or if
    it's one that would cause trouble."""
    folder = QFileDialog.getExistingDirectory(
        window, "Wohin mit den Fotos?",
        str(next((p for p in (now, *now.parents) if p.is_dir()), Path.home())))
    if not folder:
        return None
    if os.name != "nt":
        return _good_destination(window, Path(folder))
    # This drive is meant, even if another one had its letter until now.
    before = windows.noted(Path(folder))
    windows.remember(Path(folder))
    chosen = _good_destination(window, Path(folder))
    if chosen is None:
        windows.expect(Path(folder), before)
    return chosen


def _good_destination(window: QWidget, chosen: Path) -> Path | None:
    downloads, drive = personal_folder("Downloads"), drive_of(chosen)
    if drive is not None and is_read_only(drive):
        QMessageBox.warning(
            window, "FolderBuddy",
            f"Auf „{drive_name(drive)}“ lässt sich nichts speichern. Vielleicht ist "
            "ein Schreibschutz eingeschaltet, zum Beispiel mit dem kleinen Schieber "
            "an der Speicherkarte." if devices.WINDOWS else
            f"Auf „{drive_name(drive)}“ kann der Mac nichts speichern. Meistens liegt "
            "das am Windows-Format NTFS: Das kann ein Mac nur lesen.")
    elif drive is not None and drive in camera_cards(None):
        QMessageBox.warning(
            window, "FolderBuddy",
            "Das ist die Speicherkarte einer Kamera. Nimm einen Ordner auf dem "
            f"{computer()} oder auf einer externen Festplatte.")
    elif (sources.is_too_much(chosen) or chosen == downloads
            or downloads in chosen.parents):
        # Everything in there would count as "already on the Mac".
        QMessageBox.warning(window, "FolderBuddy",
                            "Nimm einen Ordner, der nur für die Fotos da ist.")
    elif not may_write(chosen):
        QMessageBox.warning(window, "FolderBuddy",
                            "In diesem Ordner darf FolderBuddy nichts speichern.")
    else:
        # Everything else on the drive is none of our business.
        return chosen / "Fotos" if chosen == drive else chosen
    return None


class SettingsScreen(Screen):
    """For whoever sets up the computer. Comes up by itself the first time."""

    STYLES = [("german", "03_März"), ("number", "03_March"), ("name", "March")]

    def __init__(self, app: "Window"):
        super().__init__()
        self.app = app
        self.dest = QLineEdit(readOnly=True)    # only through pick_destination
        self.dest.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.place = label("small")
        self.suffix = QLineEdit(maxLength=30)
        self.suffix.setPlaceholderText(
            "leer lassen oder zum Beispiel " + ("ein Name" if devices.WINDOWS else "Mama"))
        self.months = QComboBox()
        for key, text in self.STYLES:
            self.months.addItem(text, key)
        self.move_files = QCheckBox("Fotos aus Ordnern verschieben statt kopieren")
        self.example = label("small")
        self.about = label("small")

        form = QGridLayout()
        form.setHorizontalSpacing(24)
        form.setVerticalSpacing(16)
        form.setColumnStretch(1, 1)
        form.addWidget(label("text", "Fotos kommen nach"), 0, 0)
        form.addWidget(self.dest, 0, 1)
        form.addWidget(button("other", "Ändern", self._choose), 0, 2)
        form.addWidget(self.place, 1, 1, 1, 2)
        form.addWidget(label("text", "Name am Jahresordner"), 2, 0)
        form.addWidget(self.suffix, 2, 1, 1, 2)
        form.addWidget(label("text", "Monatsordner"), 3, 0)
        row = QHBoxLayout()
        row.setSpacing(20)
        self.months.setFixedWidth(150)
        row.addWidget(self.months)
        row.addWidget(self.example, 1)
        form.addLayout(row, 3, 1, 1, 2)
        form.addWidget(self.move_files, 4, 1, 1, 2)
        form.addWidget(label("small", (
            "Von Handy und Kamera" if devices.WINDOWS else "Vom iPhone")
            + " wird immer nur kopiert, dort bleibt alles, wie es ist."), 5, 1, 1, 2)
        form.setColumnMinimumWidth(0, 210)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(48, 40, 48, 34)
        layout.setSpacing(0)
        self.title = label("title")
        layout.addWidget(self.title)
        layout.addSpacing(24)
        layout.addLayout(form)
        layout.addStretch(1)
        layout.addWidget(self.about)
        layout.addSpacing(12)
        bottom = QHBoxLayout()
        bottom.setSpacing(14)
        self.next = button("next", "Speichern", self._save)
        bottom.addWidget(self.next)
        self.cancel = button("other", "Abbrechen", app.show_start)
        bottom.addWidget(self.cancel)
        bottom.addStretch(1)
        bottom.addWidget(button("quiet", "Protokoll anzeigen",
                                lambda: fb.open_folder(log_folder())))
        layout.addLayout(bottom)
        for signal in (self.dest.textChanged, self.suffix.textChanged,
                       self.months.currentIndexChanged):
            signal.connect(lambda *_: self._update_example())

    def load(self) -> None:
        settings = self.app.settings
        set_text(self.title, "Einstellungen" if is_set_up() else
                 "Wohin sollen deine Fotos?")
        self.cancel.setVisible(is_set_up())
        self.dest.setText(settings["dest"])
        self.suffix.setText(settings["year_suffix"])
        self.months.setCurrentIndex(max(0, self.months.findData(settings["month_style"])))
        self.move_files.setChecked(not settings["copy"])
        command = fb.exiftool_command()
        set_text(self.about, "Das kannst du später alles noch ändern."
                 if not is_set_up() else f"FolderBuddy {__version__}"
                 + ("" if command else ", ohne exiftool"))
        self._update_example()

    def _update_example(self) -> None:
        now = datetime.now()
        drive = drive_of(Path(self.dest.text()))
        set_text(self.place,
                 f"Das ist auf der Festplatte „{drive_name(drive)}“. Sie muss "
                 "angeschlossen sein, wenn du Fotos überträgst." if drive else
                 f"Das ist auf diesem {computer()}. Für eine externe Festplatte schließ "
                 "sie an und klick auf „Ändern“.")
        folder = (Path(self.dest.text())
                  / fb.year_folder_name(now.year, self._clean_suffix())
                  / fb.month_folder_name(now.month, self.months.currentData() or "german"))
        set_text(self.example, f"Heute: {readable(folder)}")

    def _clean_suffix(self) -> str:
        """Only what may be part of a folder name, on any drive."""
        return re.sub(r'[/\\:*?"<>|]', "", self.suffix.text()).strip(" .")

    def _choose(self) -> None:
        chosen = pick_destination(self, Path(self.dest.text()))
        if chosen is not None:
            self.dest.setText(str(chosen))
            style = style_in(chosen)        # go on like the folders in there
            if style:
                self.suffix.setText(style["year_suffix"])
                self.months.setCurrentIndex(self.months.findData(style["month_style"]))

    def _save(self) -> None:
        self.app.settings = {
            **self.app.settings,
            "dest": self.dest.text(),
            "year_suffix": self._clean_suffix(),
            "month_style": self.months.currentData(),
            "copy": not self.move_files.isChecked(),
        }
        save_settings(self.app.settings)
        self.app.show_start()


# ---------------------------------------------------------------------------
# The window
# ---------------------------------------------------------------------------

@dataclass
class Drives:
    """What look_at_drives() has found out."""
    dest: Path                  # the photo folder it was about
    moved: Path | None          # the same on the letter its drive has now
    connected: bool
    about_destination: str
    cards: list[Path]


@dataclass
class Offer:
    """What "14 neue Fotos" on the screen is about."""
    source: sources.Source
    check: sources.Check        # all albums that have been read
    files: list | None          # the list of the phone at that time


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.settings = load_settings()
        self.background = Background()
        self.phone = devices.Device(
            lambda: self.background.call(lambda: self.device_changed(self.phone)))
        self.camera = devices.Device(
            lambda: self.background.call(lambda: self.device_changed(self.camera)),
            "camera")
        self.cards: list[Path] = []     # memory cards that are plugged in
        self.job = 0                # results of older jobs are ignored
        self.transferring = False
        self.stop_requested = False
        self.last_step: Callable[[], None] = self.show_start    # for "try again"
        self.came_from_downloads = False
        self.offered: Offer | None = None       # what "14 neue Fotos" is about
        self.compared_files: list | None = None     # the last list from a phone
        self.preview_running = False
        self.waiting_for: Path | None = None    # a drive that isn't plugged in
        self.looking = False            # for drives, in the background
        self.idle = threading.Event()   # no transfer is touching any files
        self.idle.set()
        self.activity = None

        self.setWindowTitle("FolderBuddy")
        self.setAcceptDrops(True)
        self.screens = QStackedWidget()
        self.setCentralWidget(self.screens)
        self.start = StartScreen(self)
        self.device_screens = {
            "phone": (AndroidScreen if devices.WINDOWS else DeviceScreen)(self),
            "camera": CameraScreen(self)}
        self.downloads = DownloadsScreen(self)
        self.message = MessageScreen(self)
        self.transfer = TransferScreen(self)
        self.settings_screen = SettingsScreen(self)
        for screen in (self.start, *self.device_screens.values(), self.downloads,
                       self.message, self.transfer, self.settings_screen):
            self.screens.addWidget(screen)
        self.setFixedSize(880, 580)

        # Many people double-click everything. The second click must not hit
        # whatever button the next screen has in the same place.
        self.settle = QTimer(self, singleShot=True)
        self.settle.timeout.connect(lambda: self.ignore_clicks(False))

        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            QShortcut(QKeySequence(key), self, activated=self.press_next,
                      autoRepeat=False)
        if sys.platform == "darwin":
            action = QAction("Einstellungen …", self, triggered=self.show_settings)
            action.setMenuRole(QAction.MenuRole.PreferencesRole)
            action.setShortcut(QKeySequence.StandardKey.Preferences)
            self.menuBar().addMenu("Ablage").addAction(action)

        self.drives = QTimer(self, interval=1500)
        self.drives.timeout.connect(self.look_at_drives)
        self.drives.start()
        if is_set_up():
            self.show_start()
        else:
            self.show_settings()
        self.phone.start()
        if devices.WINDOWS:
            self.camera.start()
            self.look_at_drives()

    # ------------------------------------------------------------ navigation

    @property
    def screen_name(self) -> str:
        return type(self.screens.currentWidget()).__name__

    def ignore_clicks(self, ignore: bool) -> None:
        self.screens.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, ignore)

    def go(self, screen: Screen) -> None:
        self.offered = self.waiting_for = None
        self.ignore_clicks(True)
        self.settle.start(QApplication.doubleClickInterval())
        self.screens.setCurrentWidget(screen)
        if screen.next is not None:
            screen.next.setFocus()
        else:
            screen.setFocus()

    def go_back(self) -> None:
        """One step back: to the list of downloads or to the first screen."""
        if self.came_from_downloads:
            self.job += 1
            self.came_from_downloads = False
            self.go(self.downloads)
        else:
            self.show_start()

    def press_next(self) -> None:
        if self.settle.isActive():
            return
        focused = self.focusWidget()
        if isinstance(focused, QAbstractButton):
            focused.click()
        elif self.screens.currentWidget().next is not None:
            self.screens.currentWidget().next.click()

    def show_start(self) -> None:
        self.job += 1
        self.came_from_downloads = False
        self.start.show_destination(about_destination(Path(self.settings["dest"])))
        self.show_what_is_plugged_in()
        self.go(self.start)

    def show_what_is_plugged_in(self) -> None:
        self.start.phone.set_note(
            "" if self.phone.state == devices.NONE else "Ist angeschlossen")
        if devices.WINDOWS:
            self.start.camera.set_note(
                "Karte gefunden" if self.cards else
                "" if self.camera.state == devices.NONE else "Ist angeschlossen")

    def show_settings(self) -> None:
        if not self.transferring:
            self.settings_screen.load()
            self.go(self.settings_screen)

    def change_destination(self) -> None:
        chosen = pick_destination(self, Path(self.settings["dest"]))
        if chosen is not None:
            self.settings |= {"dest": str(chosen), **style_in(chosen)}
            save_settings(self.settings)
            self.show_start()

    def busy(self, title: str) -> None:
        self.message.say(title, busy=True)
        self.go(self.message)

    # ------------------------------------------------------- background jobs

    def run(self, work: Callable[[], object], done: Callable[[object], None]) -> None:
        """Run work in a thread; forget the result if the user has moved on."""
        self.job += 1
        job = self.job

        def if_current(function):
            return lambda value: function(value) if job == self.job else None
        self.background.start(work, if_current(done), if_current(self.failed))

    def is_current(self) -> Callable[[], bool]:
        job = self.job + 1  # the one run() is about to start
        return lambda: self.job != job

    # ------------------------------------------------- where the photos go

    def place(self) -> str:
        drive = drive_of(Path(self.settings["dest"]))
        return f"auf „{drive_name(drive)}“" if drive else f"auf dem {computer()}"

    def look_at_drives(self) -> None:
        """Plugging in a drive or memory card is enough, nobody has to press
        anything. Asking for them can take a moment, so not in this thread."""
        if self.looking or self.transferring:
            return
        self.looking = True
        dest = Path(self.settings["dest"])

        def work() -> Drives:
            # The drive may have another letter today than last time.
            moved = windows.find_again(dest) if os.name == "nt" else None
            drive = drive_of(moved or dest)
            return Drives(dest, moved, drive is None or is_connected(drive),
                          about_destination(moved or dest),
                          camera_cards(drive) if devices.WINDOWS else [])
        self.background.start(work, self.drives_seen, self.drives_seen)

    def drives_seen(self, found: "Drives | Exception") -> None:
        self.looking = False
        if isinstance(found, Exception) or found.dest != Path(self.settings["dest"]):
            return
        if found.moved is not None:
            log.info("%s ist jetzt %s", found.dest, found.moved)
            used = was_in_use(found.dest)
            self.settings["dest"] = str(found.moved)
            save_settings(self.settings)
            if used:
                set_in_use(found.moved)
        if found.cards != self.cards:
            self.cards = found.cards
            self.cards_changed()
        if self.waiting_for is not None and found.connected:
            self.waiting_for = None
            self.last_step()
        elif self.screens.currentWidget() is self.start:
            self.start.show_destination(found.about_destination)

    def eject(self) -> None:
        drive = drive_of(Path(self.settings["dest"]))
        name = drive_name(drive)
        self.last_step = self.eject
        self.busy("Die Festplatte wird ausgeworfen")
        self.run(lambda: eject(drive), lambda _: self.ejected(name))

    def ejected(self, name: str) -> None:
        self.message.say("Festplatte jetzt abziehen",
                         f"Deine Fotos sind sicher auf „{name}“.", back=False,
                         next=("FolderBuddy beenden", self.close),
                         other=("Weitere Fotos übertragen", self.show_start))
        self.go(self.message)

    def check_destination(self) -> Path:
        """Can photos be put there right now?"""
        dest = Path(self.settings["dest"]).expanduser()
        drive = drive_of(dest)
        if (drive is not None and not is_connected(drive)
                or not os.path.isdir(dest.anchor)):         # a network drive
            raise sources.DestinationGone
        if drive is not None and is_read_only(drive):
            raise sources.DestinationReadOnly
        if not dest.is_dir() and was_in_use(dest):
            # Starting afresh would copy every single photo again.
            new = renamed(dest) if dest.parent.is_dir() else None
            if new is None:
                raise sources.DestinationMoved
            log.info("%s heißt jetzt %s", dest, new.name)
            dest = new
            self.settings["dest"] = str(dest)
            save_settings(self.settings)
            set_in_use(dest)
        return dest

    def open_importer(self) -> fb.Importer:
        dest = self.check_destination()
        importer = fb.Importer(
            dest, year_suffix=self.settings["year_suffix"],
            month_style=self.settings["month_style"], copy=self.settings["copy"],
            log_file=log_folder() / "uebertragungen.csv", lazy=True,
            careful=drive_of(dest) is not None)     # cables get pulled
        importer.open()
        return importer

    def failed(self, error: Exception) -> None:
        """Say what went wrong and what to do about it."""
        self.finish_transfer()
        again = ("Noch einmal versuchen", self.last_step)
        dest = Path(self.settings["dest"])
        drive = drive_of(dest)
        if isinstance(error, OSError) and drive and not is_connected(drive):
            error = sources.DestinationGone()   # whatever it was, that's the reason
        if isinstance(error, fb.Cancelled):
            self.show_start()
        elif isinstance(error, sources.NotEnoughSpace):
            place = (f"Auf der Festplatte „{drive_name(drive)}“" if drive
                     else f"Auf dem {computer()}")
            self.message.say(
                f"{place} ist zu wenig Platz",
                f"Gebraucht werden {gigabytes(error.needed)}, frei sind noch "
                f"{gigabytes(error.free)}. Es wurde noch nichts übertragen.",
                next=again, image="leaf.jpg")
        elif isinstance(error, sources.DestinationGone):
            name = (f"Die Festplatte „{drive_name(drive)}“ fehlt" if drive
                    else "Der Ordner fehlt")
            self.message.say(
                name, "Deine Fotos werden darauf gesammelt. Schließ sie an, dann geht "
                      "es von allein weiter." if drive else
                f"{readable(dest)} ist nicht mehr da.", next=again)
            self.go(self.message)
            self.waiting_for = drive
            return
        elif isinstance(error, sources.DestinationReadOnly):
            self.message.say(
                f"Auf „{drive_name(drive)}“ lässt sich nichts speichern",
                "Zieh die Festplatte ab und schließ sie noch einmal an.\n"
                + ("Hilft das nicht, ist ein Schreibschutz eingeschaltet."
                   if devices.WINDOWS else
                   "Hilft das nicht, ist sie wahrscheinlich für Windows eingerichtet "
                   "(NTFS). Dann kann der Mac sie nur lesen."), next=again)
        elif isinstance(error, StillInUse):
            self.message.say(
                f"„{drive_name(drive)}“ wird noch benutzt" if drive
                else "Das geht noch nicht",
                "Schließ die Fotos und Fenster, die du von der Festplatte geöffnet "
                "hast, und versuch es dann noch einmal.",
                back=False, next=again, other=("Zurück zum Anfang", self.show_start))
        elif isinstance(error, sources.DestinationMoved):
            def start_over() -> None:
                set_in_use(None)
                self.last_step()
            self.message.say(
                f"Der Ordner „{dest.name}“ ist weg",
                f"Darin sind deine Fotos. Er gehört hierhin: {readable(dest.parent)}\n"
                "Vielleicht wurde er verschoben oder liegt im Papierkorb. Leg ihn "
                "zurück, dann geht es weiter.",
                next=again, other=("Neuen Ordner anfangen", start_over))
        elif isinstance(error, sources.BadSource):
            self.message.say("Das hat nicht geklappt", str(error),
                             next=("Anderen Ordner auswählen", self.pick_folder))
        elif isinstance(error, PermissionError) and devices.WINDOWS:
            self.message.say(
                "Windows lässt FolderBuddy nicht in diesen Ordner",
                "Nimm einen anderen Ordner, oder versuch es noch einmal.",
                small=str(error), next=again,
                other=("Einstellungen", self.show_settings))
        elif isinstance(error, PermissionError):
            self.message.say(
                "FolderBuddy darf den Ordner nicht öffnen",
                "Erlaube es in den Systemeinstellungen unter „Datenschutz & "
                "Sicherheit“, „Dateien & Ordner“.",
                next=("Systemeinstellungen öffnen", open_privacy_settings),
                other=again)
        else:
            self.message.say(
                "Das hat nicht geklappt",
                "Es ist kein Foto verloren gegangen.",
                small=f"{type(error).__name__}: {error}", next=again)
        self.go(self.message)

    # ----------------------------------------------------- phone and camera

    def device_changed(self, device: devices.Device) -> None:
        self.show_what_is_plugged_in()
        screen, offered = self.screens.currentWidget(), self.offered
        if screen is self.transfer:
            self.update_transfer_hint()
        elif screen is self.device_screens[device.kind]:
            screen.update_from(device)
            self.compare_files_of(device)
        elif offered is not None and getattr(offered.source, "device", None) is device:
            # "14 neue Fotos" is on the screen. Has something changed since?
            if device.state == devices.NONE:
                if offered.check.new:
                    self.show_device(device.kind)               # cable pulled
            elif device.files is not offered.files:
                self.compare_files_of(device)                   # a photo more

    def compare_files_of(self, device: devices.Device) -> None:
        """Once for every list. News from the phone can come in quick succession."""
        if device.state == devices.READY and device.files is not self.compared_files:
            self.compared_files = device.files
            self.compare(sources.DeviceSource(device))

    def cards_changed(self) -> None:
        self.show_what_is_plugged_in()
        source = self.offered.source if self.offered else None
        if self.screens.currentWidget() is self.device_screens["camera"]:
            if self.cards:
                self.show_device("camera")
        elif (isinstance(source, sources.CardSource) and self.offered.check.new
                and source.is_gone()):
            self.show_device("camera")

    def show_device(self, kind: str) -> None:
        self.job += 1
        self.last_step = lambda: self.show_device(kind)
        try:
            self.check_destination()    # now, not after minutes of reading the phone
        except Exception as e:
            self.failed(e)
            return
        # During a transfer nobody has looked whether they are still there.
        cards = self.cards = [card for card in self.cards if os.path.isdir(card)]
        if kind == "camera" and cards:
            self.compare(lambda cancelled: sources.CardSource.from_cards(cards, cancelled))
            return
        if not devices.available(kind):
            self.message.say("Das geht hier nicht",
                             "Kopier die Fotos zuerst in einen Ordner.",
                             next=("Ordner auswählen", self.pick_folder))
            self.go(self.message)
            return
        device = self.camera if kind == "camera" else self.phone
        self.compared_files = None
        self.go(self.device_screens[kind])
        device.open([name for name, ticked in load_choices().get("albums", {}).items()
                     if ticked] or None)
        self.device_changed(device)

    def albums_of(self, source: sources.Source) -> list[tuple[str, bool]]:
        """The albums on this phone, and whether they are ticked."""
        if not source.is_device or len(source.device.albums) < 2:
            return []
        choice = load_choices().get("albums", {})
        return [(name, was_read and choice.get(name, True))
                for name, was_read in source.device.albums]

    def choose_albums(self, ticked: set[str]) -> None:
        """Somebody has ticked a box, or the opposite."""
        offered = self.offered
        if offered is None or self.transferring:
            return
        device = offered.source.device
        save_choices(albums=load_choices().get("albums", {})
                     | {name: name in ticked for name, _ in device.albums})
        read = {name for name, was_read in device.albums if was_read}
        if ticked <= read:
            self.show_found(offered.source, offered.check)
        else:
            self.go(self.device_screens[device.kind])
            device.open(sorted(read | ticked))
            self.device_changed(device)

    # ---------------------------------------------------------- folder, ZIP

    def show_downloads(self) -> None:
        self.last_step = self.show_downloads
        folder = personal_folder("Downloads")
        cancelled = self.is_current()

        def work() -> tuple[list[sources.Download], bool]:
            if not folder.is_dir():
                return [], False
            importer = self.open_importer()
            try:
                return (sources.find_downloads(folder, importer, cancelled),
                        sources.download_running(folder))
            finally:
                importer.close()

        self.busy("Downloads werden durchgesehen")
        self.run(work, lambda found: self.downloads_found(*found))

    def downloads_found(self, downloads: list[sources.Download],
                        still_loading: bool) -> None:
        set_text(self.downloads.hint, self.downloads.STILL_LOADING if still_loading
                 else self.downloads.DROP_HERE)
        if not downloads and still_loading:
            self.message.say(
                "Der Download läuft noch",
                "Warte, bis er fertig ist, und sieh dann noch einmal nach.",
                next=("Noch einmal nachsehen", self.show_downloads),
                other=("Anderen Ordner auswählen", self.pick_folder))
            self.go(self.message)
            return
        if not downloads:
            self.message.say(
                "In „Downloads“ sind keine Fotos",
                "Liegen sie woanders, dann such den Ordner aus." if devices.WINDOWS else
                "Lade deine Fotos zuerst aus der iCloud herunter. Liegen sie "
                "woanders, dann such den Ordner aus.",
                next=("Ordner auswählen", self.pick_folder),
                other=("Noch einmal nachsehen", self.show_downloads))
            self.go(self.message)
            return
        downloads.sort(key=lambda d: (not d.check.new, -d.when.timestamp()))
        self.downloads.show_downloads(downloads)
        self.go(self.downloads)

    def load_first_photo(self, download: sources.Download, row: DownloadRow) -> None:
        """A small preview, so nobody has to guess from a folder name."""
        def work() -> list[QImage]:
            items = download.check.new or download.source.items()
            return previews_from(download.source, items, 1, 70)

        def done(images: list[QImage]) -> None:
            if images:
                try:
                    row.photo = QPixmap.fromImage(images[0])
                    row.update()
                except RuntimeError:
                    pass  # the list was rebuilt in the meantime
        self.background.start(work, done, lambda e: None)

    def show_what_is_in(self, source: sources.Source, check: sources.Check) -> None:
        """Replace the fern with a few of the photos that were found."""
        job = self.job

        def done(images: list[QImage]) -> None:
            if images and job == self.job and not self.transferring:
                self.message.print.show_photos([QPixmap.fromImage(i) for i in images])
        self.background.start(lambda: previews_from(source, check.new, 3), done,
                              lambda e: None)

    def choose_download(self, download: sources.Download) -> None:
        self.came_from_downloads = True
        download.source.keep_originals = self.settings["copy"]
        self.last_step = lambda: self.compare(download.source)
        self.compared(download.source, download.check)

    def pick_folder(self) -> None:
        last = load_choices().get("folder", "")
        folder = QFileDialog.getExistingDirectory(
            self, "Ordner mit Fotos auswählen",
            last if last and os.path.isdir(last) else str(personal_folder("Downloads")))
        if folder:
            save_choices(folder=folder)
            self.use_paths([Path(folder)])

    def use_paths(self, paths: list[Path]) -> None:
        """A folder, a ZIP file, or single photos dropped into the window."""
        self.came_from_downloads = self.screens.currentWidget() is self.downloads
        self.last_step = lambda: self.use_paths(paths)
        # On the card of a camera everything stays where it is.
        keep = self.settings["copy"] or any(
            path == card or card in path.parents for path in paths for card in self.cards)
        if len(paths) == 1 and paths[0].suffix.lower() == ".zip":
            self.compare(lambda _cancelled: sources.ZipSource(paths[0]))
        elif len(paths) == 1 and paths[0].is_dir():
            self.compare(lambda cancelled: sources.FolderSource.from_folder(
                paths[0], cancelled=cancelled, keep_originals=keep))
        else:
            def collect(cancelled) -> sources.FolderSource:
                files = [p for p in paths if p.is_file() and sources.is_media(p.name)]
                for folder in paths:
                    if folder.is_dir():
                        files += sources.FolderSource.from_folder(
                            folder, cancelled=cancelled).paths
                return sources.FolderSource(files, "Fotos", keep_originals=keep)
            self.compare(collect)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls() and not self.transferring:
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        paths = [Path(u.toLocalFile()) for u in event.mimeData().urls()
                 if u.isLocalFile()]
        if paths:
            event.acceptProposedAction()
            # Let Finder go before we start working.
            QTimer.singleShot(0, lambda: self.use_paths(paths))

    # ------------------------------------------------------- what's new here

    def compare(self, source: sources.Source | Callable[..., sources.Source]) -> None:
        cancelled = self.is_current()

        def work() -> tuple[sources.Source, sources.Check]:
            start = time.monotonic()
            actual = source(cancelled) if callable(source) else source
            importer = self.open_importer()
            try:
                check = sources.check(actual, importer, cancelled, known_doubles())
            finally:
                importer.close()
            log.info("%s: %d neu, %d schon da (nach %.1f s)", type(actual).__name__,
                     len(check.new), check.known, time.monotonic() - start)
            return actual, check

        if (self.screens.currentWidget() not in self.device_screens.values()
                or not isinstance(source, sources.DeviceSource)):
            self.busy("Neue Fotos werden gesucht")
        self.run(work, lambda result: self.compared(*result))

    def compared(self, source: sources.Source, check: sources.Check) -> None:
        if isinstance(source, sources.CardSource) and source.is_gone():
            self.show_device("camera")      # taken out in the meantime
            return
        self.show_found(source, check)
        self.go(self.message)
        self.offered = Offer(source, check,
                             source.device.files if source.is_device else None)
        if check.new and not source.is_device:
            self.show_what_is_in(source, check)

    def show_found(self, source: sources.Source, check: sources.Check) -> None:
        say, kind = self.message.say, source.kind
        image = self.device_screens[kind].PICTURES[1] if kind else "leaf.jpg"
        albums = self.albums_of(source)
        if albums:
            check = check.only({name for name, ticked in albums if ticked})
        if check.new:
            known = ""
            if check.known:
                known = (f"Eins hast du schon {self.place()}, das wird übersprungen."
                         if check.known == 1 else
                         f"{number(check.known)} hast du schon {self.place()}, "
                         "die werden übersprungen.")
            stays = (f"{capital(words(kind).on)} bleibt alles, wie es ist." if kind
                     else "" if getattr(source, "keep_originals", True)
                     else "Danach sind sie nicht mehr im alten Ordner.")
            say(amount(check.photos, check.videos, new=True),
                "\n".join(filter(None, (known, stays)))
                or "Du brauchst nur noch auf den gelben Knopf zu drücken.",
                small=self.left_behind(source), image=image, albums=albums,
                next=("Jetzt übertragen", lambda: self.begin(source, check)))
        elif albums and not any(ticked for _, ticked in albums):
            say("Nichts ausgewählt", "Kreuz an, was du übertragen möchtest.",
                image=image, albums=albums)
        elif check.known:
            say(f"Alles schon {self.place()}", "Hier sind keine neuen Fotos dabei.",
                small=self.left_behind(source), image=image, albums=albums,
                **self.last_buttons([]))
        elif kind:
            say(f"{capital(words(kind).the)} zeigt keine Fotos",
                "Entsperr es, zieh das Kabel ab und steck es noch einmal ein."
                if kind == "phone" else "Steckt die richtige Speicherkarte drin?",
                small=self.left_behind(source), image=image, albums=albums,
                next=("Noch einmal versuchen", lambda: self.show_device(kind)))
        else:
            say("Hier sind keine Fotos",
                "In diesem Ordner liegen keine Fotos oder Videos.",
                next=("Anderen Ordner auswählen", self.pick_folder))

    def left_behind(self, source: sources.Source, finished: bool = False) -> str:
        """What is on the phone only. Nobody should find that out after having
        deleted the photos there."""
        if not source.kind:
            return ""
        on = words(source.kind).on
        notes = []
        if source.is_device and source.device.icloud_photos:
            notes.append(f"Auf diesem {on.split()[-1]} ist iCloud-Fotos eingeschaltet. "
                         "Fotos, die nur in der iCloud liegen, kommen nicht durch das "
                         "Kabel.")
        albums = self.albums_of(source)
        skipped = [name for name, ticked in albums if not ticked]
        if finished and skipped:
            notes.append(f"Nicht dabei: {', '.join(skipped[:3])}"
                         + (" …" if len(skipped) > 3 else ""))
        if ("WhatsApp", True) in albums:
            notes.append("Bilder, die du selbst mit WhatsApp verschickt hast, sind "
                         "nicht dabei.")
        if names := source.unknown():
            notes.append(
                ("Eine Datei bleibt" if len(names) == 1 else
                 f"{number(len(names))} Dateien bleiben")
                + f" nur {on}, weil FolderBuddy sie nicht kennt: "
                + ", ".join(names[:3]) + (" …" if len(names) > 3 else ""))
        return "\n".join(notes)

    # -------------------------------------------------------------- transfer

    def begin(self, source: sources.Source, check: sources.Check) -> None:
        if self.transferring:
            return
        self.transferring, self.stop_requested = True, False
        self.source = source
        self.previewed: Path | None = None
        screen = self.transfer
        screen.table.clear()
        screen.stop.setEnabled(True)
        self.count = check.total
        self.noun = "Foto" if check.photos else "Video"
        self.show_progress(sources.Progress(0, len(check.new), 0, max(1, check.bytes)))
        self.update_transfer_hint()
        self.go(screen)
        self.idle.clear()
        if os.name == "nt":
            windows.keep_awake(True)
        if sys.platform == "darwin":  # no falling asleep halfway through
            from Foundation import NSActivityUserInitiated, NSProcessInfo
            self.activity = NSProcessInfo.processInfo() \
                .beginActivityWithOptions_reason_(NSActivityUserInitiated,
                                                  "Fotos werden übertragen")

        def on_progress(p: sources.Progress) -> None:
            snapshot = sources.Progress(p.files, p.total_files, p.bytes,
                                        p.total_bytes, p.latest)
            self.background.call(lambda: self.show_progress(snapshot))

        def work() -> tuple[sources.Result, list[QImage]]:
            start = time.monotonic()
            try:
                importer = self.open_importer()
                try:
                    result = sources.transfer(source, check.new, importer,
                                              on_progress,
                                              lambda: self.stop_requested)
                    if result.total:
                        set_in_use(importer.dest)
                    if result.doubles and source.kind == "phone":
                        save_choices(doubles=known_doubles() + [
                            (item.name, item.size) for item in result.doubles])
                finally:
                    importer.close()
            finally:
                self.idle.set()
            if hasattr(os, "sync"):
                os.sync()  # really on the disk before we say "fertig"
            if not importer.dest.is_dir():
                raise sources.DestinationGone
            log.info("Übertragen: %d Fotos, %d Videos, %d doppelt, %d Fehler, %s "
                     "(nach %.1f s)", result.photos, result.videos, len(result.doubles),
                     len(result.failed), result.ended, time.monotonic() - start)
            return result, [image for p in result.latest
                            if (image := preview(p)) is not None]

        self.run(work, lambda outcome: self.transferred(*outcome))

    def show_progress(self, p: sources.Progress) -> None:
        if not self.transferring:
            return
        # Count like a person: a Live Photo is one photo, not two files.
        position = min(self.count, 1 + int(p.files * self.count / max(1, p.total_files)))
        set_text(self.transfer.title, "Wird abgebrochen" if self.stop_requested else
                 f"{self.noun} {number(position)} von {number(self.count)}"
                 if self.count > 1 else f"Dein {self.noun} wird übertragen")
        self.transfer.bar.set_value(min(1.0, p.bytes / p.total_bytes))
        if p.latest is not None and p.latest != self.previewed and not self.preview_running:
            self.previewed = p.latest
            self.preview_running = True
            self.background.start(lambda: preview(p.latest), self.preview_loaded,
                                  lambda e: self.preview_loaded(None))

    def preview_loaded(self, image: QImage | None) -> None:
        if self.transferring:
            self.transfer.table.add(QPixmap.fromImage(image) if image is not None
                                    else picture("movie.jpg"))
        # One print at a time, or the table would flicker.
        QTimer.singleShot(700, self._allow_next_preview)

    def _allow_next_preview(self) -> None:
        self.preview_running = False

    def update_transfer_hint(self) -> None:
        if not self.transferring:
            return
        on_drive = drive_of(Path(self.settings["dest"])) is not None
        source, until = self.source, "bis alles übertragen ist."
        if source.is_device:
            name = words(source.kind).the.split()[-1]
            text = (f"Entsperr bitte {words(source.kind).your}, dann geht es weiter."
                    if source.device.state == devices.LOCKED else
                    f"Lass {name} und Festplatte angeschlossen, {until}" if on_drive
                    else f"Lass das Kabel stecken, {until}")
        elif source.kind:
            text = (f"Lass Speicherkarte und Festplatte angeschlossen, {until}"
                    if on_drive else f"Lass die Speicherkarte stecken, {until}")
        else:
            text = (f"Lass die Festplatte angeschlossen, {until}" if on_drive else
                    "Das läuft von allein. Lass das Fenster einfach offen.")
        set_text(self.transfer.hint, text)

    def cancel_transfer(self) -> None:
        self.stop_requested = True
        self.transfer.stop.setEnabled(False)
        set_text(self.transfer.title, "Wird abgebrochen")

    def finish_transfer(self) -> None:
        self.transferring = False
        if os.name == "nt":
            windows.keep_awake(False)
        if self.activity is not None:
            from Foundation import NSProcessInfo
            NSProcessInfo.processInfo().endActivity_(self.activity)
            self.activity = None

    def transferred(self, result: sources.Result, previews: list[QImage]) -> None:
        self.finish_transfer()
        photos = [QPixmap.fromImage(image) for image in previews]
        arrived = amount(result.photos, result.videos)
        is_one = result.total == 1
        view = ("Fotos ansehen", lambda: self.open_photos(result.folders))
        more = ("Weitere Fotos übertragen", self.show_start)
        place = self.place()
        say = self.message.say
        kind, card = self.source.kind, self.source.kind and not self.source.is_device
        if result.ended in ("unplugged", "stuck"):
            the = words(kind).the
            if card:
                title, what = "Die Speicherkarte fehlt", "Steck die Karte wieder ein"
            elif result.ended == "unplugged":
                title, what = (f"{capital(the)} ist nicht mehr verbunden",
                               "Steck das Kabel wieder ein")
            else:
                title, what = (f"{capital(the)} antwortet nicht mehr",
                               "Zieh das Kabel ab und "
                               + ("schalte die Kamera aus und wieder ein. "
                                  if kind == "camera" else f"entsperr {the}. ")
                               + "Steck das Kabel wieder ein")
            say(title,
                (f"{arrived} {'ist' if is_one else 'sind'} schon sicher {place}. "
                 if result.total else "") + what
                + ", dann geht es mit dem Rest weiter.",
                image=self.device_screens[kind].PICTURES[0], back=False,
                next=("Weiter übertragen", lambda: self.show_device(kind)),
                other=view if result.total
                else ("Zurück zum Anfang", self.show_start))
        elif result.ended == "cancelled":
            say("Abgebrochen",
                (f"{arrived} {'ist' if is_one else 'sind'} schon {place}. "
                 if result.total else "")
                + "Den Rest kannst du jederzeit nachholen.",
                photos=photos, back=False,
                next=("Weiter übertragen", self.last_step),
                other=("Zurück zum Anfang", self.show_start))
        elif result.failed:
            many = len(result.failed)
            say("Fast alles hat geklappt" if result.total else "Das hat nicht geklappt",
                (f"{arrived} {'ist' if is_one else 'sind'} {place}. "
                 if result.total else "")
                + ("Eine Datei ließ" if many == 1 else f"{number(many)} Dateien ließen")
                + " sich nicht übertragen.",
                small="\n".join(f.split(": ", 1)[0] for f in result.failed[:3])
                      + (f"\nund {many - 3} weitere" if many > 3 else ""),
                photos=photos, back=False,
                next=("Noch einmal versuchen", self.last_step),
                other=view if result.total else more)
        elif not result.total:
            self.came_from_downloads = False    # "Zurück" leads to the start now
            say(f"Alles schon {place}", "Es waren keine neuen Fotos dabei.",
                small=self.left_behind(self.source, finished=True),
                **{"back": False, "other": more, **self.last_buttons([])})
        else:
            self.came_from_downloads = False
            unplug = ""
            thing = ("Die Speicherkarte kannst du jetzt herausnehmen" if card else
                     f"{capital(words(kind).the)} kannst du jetzt abziehen" if kind
                     else "")
            if drive_of(Path(self.settings["dest"])) is not None:
                unplug = (f"\n{thing}, die Festplatte erst nach dem Auswerfen." if kind
                          else "\nWirf die Festplatte aus, bevor du sie abziehst.")
            elif kind:
                unplug = (f"\n{thing}." if card else
                          "\nDas Kabel kannst du jetzt abziehen.")
            notes = [self.left_behind(self.source, finished=True)]
            if n := len(result.doubles):    # fewer than announced: why?
                notes.insert(0, "Ein Foto war doppelt und wurde übersprungen." if n == 1
                             else f"{number(n)} waren doppelt und wurden übersprungen.")
            say("Fertig!",
                f"{arrived} {'ist' if is_one else 'sind'} jetzt {place}." + unplug,
                small="\n".join(filter(None, notes)), photos=photos,
                **{"back": False, "other": more, **self.last_buttons(result.folders)})
        self.go(self.message)
        QApplication.alert(self)

    def last_buttons(self, folders: list[Path]) -> dict:
        """What to do when everything is there. A drive has to be ejected; that
        is what people forget, so it's the yellow button."""
        view = ("Fotos ansehen", lambda: self.open_photos(folders))
        if drive_of(Path(self.settings["dest"])) is None:
            return {"next": view}
        return {"next": ("Festplatte auswerfen", self.eject), "other": view,
                "back": True}

    def open_photos(self, folders: list[Path]) -> None:
        """Straight to the month if everything went there, otherwise one up."""
        dest = Path(self.settings["dest"]).expanduser()
        target = folders[0] if len(folders) == 1 else dest
        fb.open_folder(target if target.is_dir() else dest)

    # ------------------------------------------------------------------ quit

    def closeEvent(self, event) -> None:
        if self.transferring:
            box = QMessageBox(self)
            box.setText("Es werden noch Fotos übertragen.")
            box.setInformativeText(f"Was schon {self.place()} ist, bleibt dort.")
            stay = box.addButton("Weiter übertragen", QMessageBox.ButtonRole.RejectRole)
            box.addButton("Beenden", QMessageBox.ButtonRole.DestructiveRole)
            box.setDefaultButton(stay)
            box.exec()
            if box.clickedButton() == stay:
                event.ignore()
                return
            self.stop_requested = True
            self.idle.wait(10)  # clean up the photo that is half copied
        self.finish_transfer()
        self.phone.stop()
        self.camera.stop()
        event.accept()

    def come_forward(self) -> None:
        """Somebody has started the app a second time."""
        self.showNormal()
        self.raise_()
        self.activateWindow()


def open_privacy_settings() -> None:
    subprocess.Popen(["open", "x-apple.systempreferences:com.apple.settings."
                              "PrivacySecurity.extension?Privacy_FilesAndFolders"])


# ---------------------------------------------------------------------------
# Start
# ---------------------------------------------------------------------------

def self_check() -> int:
    """`--check`: does this installation have everything it needs?"""
    ok = True

    def report(what: str, result: object, good: bool = True) -> None:
        nonlocal ok
        ok = ok and good
        print(f"{'ok ' if good else 'NO '} {what}: {result}", flush=True)

    report("FolderBuddy", f"{__version__} on {platform.system()} "
                          f"{platform.mac_ver()[0] or platform.version()} "
                          f"{platform.machine()}")
    command = fb.exiftool_command()
    try:
        version = subprocess.run([*command, "-ver"], capture_output=True, text=True,
                                 timeout=30).stdout.strip()
    except (TypeError, OSError, subprocess.TimeoutExpired) as e:
        version = f"missing ({e})"
    report("exiftool", version, version[:1].isdigit())
    names = ["leaf.jpg", "movie.jpg", "arrow.png", "check.png",
             "AtkinsonHyperlegibleNext-Regular.ttf", "AtkinsonHyperlegibleNext-Bold.ttf",
             *(("start_android.jpg", "start_camera.jpg", "start_pc.jpg",
                *AndroidScreen.PICTURES, *CameraScreen.PICTURES) if devices.WINDOWS else
               ("start_phone.jpg", "start_mac.jpg", *DeviceScreen.PICTURES))]
    missing = [n for n in names if not (fb.APP_DIR / "pictures" / n).is_file()]
    report("pictures and font", missing or "complete", not missing)
    if os.name == "nt":
        photo = fb.APP_DIR / "pictures" / "leaf.jpg"
        report("folders", f"{personal_folder('Pictures')}, {personal_folder('Downloads')}")
        report("drives", ", ".join(
            f"{windows.name_of(d)}{' external' if windows.is_external(d) else ''}"
            for d in windows.drives()))
        report("previews", (windows.thumbnail(photo, 200) or ("none",))[1:])
    for kind in devices.FAKE_FOLDERS:
        if not devices.available(kind):
            report(f"access to a {kind}", "not on this system")
            continue
        helper = subprocess.Popen(devices.Device(kind=kind).command(),
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True)
        try:
            code = helper.wait(timeout=3)  # it should wait for a phone instead
            report(f"access to a {kind}", f"helper ends with {code} "
                   + (helper.stdout.read() + helper.stderr.read())[-800:], False)
        except subprocess.TimeoutExpired:
            helper.stdin.close()
            code = helper.wait(timeout=10)
            report(f"access to a {kind}", f"helper runs, ends with {code}"
                   + "".join(f"\n    {line}" for line in helper.stdout), code == 0)
    return 0 if ok else 1


def create_app() -> QApplication:
    app = QApplication(sys.argv[:1])
    app.setApplicationName("FolderBuddy")
    app.setApplicationVersion(__version__)
    app.setStyle("Fusion")  # the same everywhere; our own style goes on top
    app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    for font in ("Regular", "Bold"):
        QFontDatabase.addApplicationFont(
            str(fb.APP_DIR / "pictures" / f"AtkinsonHyperlegibleNext-{font}.ttf"))
    app.setStyleSheet(STYLE.replace("PICTURES",
                                    (fb.APP_DIR / "pictures").as_posix()))
    if sys.platform != "darwin":  # there the icon comes with the app
        app.setWindowIcon(QIcon(str(fb.APP_DIR / "pictures" / "icon.png")))
    QLocale.setDefault(QLocale(QLocale.Language.German, QLocale.Country.Germany))
    translator = QTranslator(app)
    if translator.load("qtbase_de", QLibraryInfo.path(
            QLibraryInfo.LibraryPath.TranslationsPath)):
        app.installTranslator(translator)
    return app


def main() -> int:
    if "--check" in sys.argv:
        return self_check()
    if "--cli" in sys.argv:
        fb.CONFIG_PATH = data_folder() / "folderbuddy-cli.ini"  # not inside the app
        return fb.main([a for a in sys.argv[1:] if a != "--cli"])
    if os.name == "nt" and not windows.is_first():
        return 0    # the window that is open already comes forward
    fb.DATES_WITHOUT_EXIFTOOL = True
    start_logging()
    log.info("FolderBuddy %s gestartet, exiftool: %s", __version__,
             fb.exiftool_command())
    app = create_app()
    window = Window()
    window.show()
    window.raise_()
    if os.name == "nt":
        def listen() -> None:
            while True:
                windows.wait_for_second_start()
                window.background.call(window.come_forward)
        threading.Thread(target=listen, daemon=True).start()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())

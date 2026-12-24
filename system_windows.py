"""
FolderBuddy — what only Windows can tell: which drives are external and how to
eject them, where a camera's memory card is, previews of videos, and so on.

Drives have letters here, and letters move. The backup drive that was E: last
time can be F: today, because the memory card was plugged in first. So a drive is
recognised by the serial number of its file system, never by the letter alone:
otherwise the photos might end up on the memory card.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import tempfile
import time
import uuid
from ctypes import POINTER, byref, c_void_p, c_wchar_p, sizeof
from ctypes.wintypes import BOOL, BYTE, DWORD, HANDLE, HWND, LONG, UINT, WORD
from dataclasses import dataclass
from pathlib import Path


def _library(name: str, **functions) -> ctypes.WinDLL:
    """Load a DLL and say what its functions take and return. Without that,
    ctypes would cut 64-bit handles in half."""
    dll = ctypes.WinDLL(name, use_last_error=True)
    for function, (result, *arguments) in functions.items():
        getattr(dll, function).restype = result
        getattr(dll, function).argtypes = arguments
    return dll


class GUID(ctypes.Structure):
    _fields_ = [("bytes", BYTE * 16)]


def guid(text: str) -> GUID:
    return GUID.from_buffer_copy(uuid.UUID(text).bytes_le)


kernel32 = _library(
    "kernel32",
    GetLogicalDrives=(DWORD,),
    GetDriveTypeW=(UINT, c_wchar_p),
    GetVolumeInformationW=(BOOL, c_wchar_p, c_wchar_p, DWORD, POINTER(DWORD),
                           POINTER(DWORD), POINTER(DWORD), c_wchar_p, DWORD),
    SetErrorMode=(UINT, UINT),
    CreateFileW=(HANDLE, c_wchar_p, DWORD, DWORD, c_void_p, DWORD, DWORD, HANDLE),
    CloseHandle=(BOOL, HANDLE),
    DeviceIoControl=(BOOL, HANDLE, DWORD, c_void_p, DWORD, c_void_p, DWORD,
                     POINTER(DWORD), c_void_p),
    SetThreadExecutionState=(DWORD, DWORD),
    CreateMutexW=(HANDLE, c_void_p, BOOL, c_wchar_p),
    CreateEventW=(HANDLE, c_void_p, BOOL, BOOL, c_wchar_p),
    SetEvent=(BOOL, HANDLE),
    WaitForSingleObject=(DWORD, HANDLE, DWORD),
)
user32 = _library(
    "user32",
    SystemParametersInfoW=(BOOL, UINT, UINT, c_void_p, UINT),
    AllowSetForegroundWindow=(BOOL, DWORD),
)
ole32 = _library(
    "ole32",
    CoInitializeEx=(LONG, c_void_p, DWORD),
    CoUninitialize=(None,),
    CoTaskMemFree=(None, c_void_p),
)
shell32 = _library(
    "shell32",
    SHGetKnownFolderPath=(LONG, POINTER(GUID), DWORD, HANDLE, POINTER(c_void_p)),
    SHCreateItemFromParsingName=(LONG, c_wchar_p, c_void_p, POINTER(GUID),
                                 POINTER(c_void_p)),
)

# No "Es befindet sich kein Datenträger im Laufwerk" for empty card readers.
kernel32.SetErrorMode(1)    # SEM_FAILCRITICALERRORS

INVALID_HANDLE = HANDLE(-1).value


# ---------------------------------------------------------------------------
# Drives
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Volume:
    serial: int
    label: str
    format: str         # NTFS, exFAT, FAT32
    read_only: bool


# What we know about the drive that holds the photos, by its letter: E:\ -> Volume.
# Set by expect() and remember().
_expected: dict[Path, Volume] = {}


def drives() -> list[Path]:
    mask = kernel32.GetLogicalDrives()
    return [Path(f"{chr(65 + i)}:\\") for i in range(26) if mask >> i & 1]


def volume(root: Path) -> Volume | None:
    """What is in this drive now? None if it's empty, locked or not there."""
    label, name = ctypes.create_unicode_buffer(261), ctypes.create_unicode_buffer(261)
    serial, flags = DWORD(), DWORD()
    if not kernel32.GetVolumeInformationW(str(root), label, 261, byref(serial), None,
                                          byref(flags), name, 261):
        return None
    return Volume(serial.value, label.value, name.value,
                  bool(flags.value & 0x80000))      # FILE_READ_ONLY_VOLUME


class _Handle:
    """An opened drive: with _Handle(r"\\\\.\\E:") as handle: …"""

    def __init__(self, path: str, access: int = 0):     # 0: only ask about it
        self.path, self.access = path, access

    def __enter__(self) -> "_Handle":
        self.handle = kernel32.CreateFileW(
            self.path, self.access, 3, None, 3, 0, None)    # shared, existing
        if self.handle == INVALID_HANDLE:
            raise ctypes.WinError(ctypes.get_last_error())
        return self

    def __exit__(self, *_exc) -> None:
        kernel32.CloseHandle(self.handle)

    def control(self, code: int, given: bytes = b"", room: int = 0) -> bytes:
        answer, length = ctypes.create_string_buffer(max(1, room)), DWORD()
        if not kernel32.DeviceIoControl(self.handle, code, given or None, len(given),
                                        answer if room else None, room,
                                        byref(length), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return answer.raw[:length.value]


def _device(root: Path) -> str:
    return f"\\\\.\\{root.drive}"


REMOVABLE, FIXED = 2, 3                     # GetDriveType
USB, FIREWIRE, SD, MMC, IMAGE = 7, 4, 12, 13, 15    # STORAGE_BUS_TYPE


def _connection(root: Path) -> tuple[int, bool]:
    """(how the drive is connected, whether its medium can be taken out)"""
    try:
        with _Handle(_device(root)) as handle:
            # IOCTL_STORAGE_QUERY_PROPERTY -> STORAGE_DEVICE_DESCRIPTOR
            answer = handle.control(0x2D1400, bytes(12), 1024)
    except OSError:
        return 0, False
    return (int.from_bytes(answer[28:32], "little"), bool(answer[10])
            ) if len(answer) >= 32 else (0, False)


def is_external(root: Path) -> bool:
    kind = kernel32.GetDriveTypeW(str(root))
    if kind != FIXED:
        return kind == REMOVABLE
    # Hard disks say "fixed" at the end of a cable, too.
    return _connection(root)[0] in (USB, FIREWIRE, SD, MMC, IMAGE)


def is_built_in(root: Path) -> bool:
    return kernel32.GetDriveTypeW(str(root)) == FIXED and not is_external(root)


def drive_of(path: Path) -> Path | None:
    """E:\\ for everything on an external drive, otherwise None."""
    root = Path(path.anchor)
    if len(root.drive) != 2:                # \\server\folder
        return None
    if root not in drives() or not _is_expected(root):
        return root                         # only external drives disappear
    return root if is_external(root) else None


def _is_expected(root: Path) -> bool:
    known, now = _expected.get(root), volume(root)
    return known is None or now is None or now.serial == known.serial


def is_connected(root: Path) -> bool:
    return volume(root) is not None and _is_expected(root)


def is_read_only(root: Path) -> bool:
    found = volume(root)
    return found is not None and found.read_only


def name_of(root: Path) -> str:
    """Backup (E:), as in Explorer."""
    now = volume(root) if _is_expected(root) else None
    label = (now or _expected.get(root) or Volume(0, "", "", False)).label
    if now is None:
        return label or root.drive
    return f"{label} ({root.drive})" if label else f"Laufwerk {root.drive}"


def remember(path: Path) -> str:
    """Note which drive this is. The text goes into the settings, for expect()."""
    root = Path(path.anchor)
    found = volume(root) if len(root.drive) == 2 else None
    if found is not None:
        _expected[root] = found
    return noted(path)


def noted(path: Path) -> str:
    known = _expected.get(Path(path.anchor))
    return f"{known.serial:08X} {known.label}".strip() if known else ""


def expect(path: Path, text: str) -> None:
    """The opposite of noted()."""
    serial, _, label = text.partition(" ")
    try:
        _expected[Path(path.anchor)] = Volume(int(serial, 16), label, "", False)
    except ValueError:                      # nothing noted yet
        _expected.pop(Path(path.anchor), None)


def find_again(path: Path) -> Path | None:
    """The path with the letter that its drive has today, if that has changed."""
    root = Path(path.anchor)
    known = _expected.get(root)
    if known is None or is_connected(root):
        return None
    for other in drives():
        found = volume(other)
        if other != root and found is not None and found.serial == known.serial:
            _expected[other] = known
            return other / path.relative_to(root)
    return None


# One of these folders is on every memory card that has been in a camera. Sony
# keeps its videos in PRIVATE.
CARD_MARKS = ("DCIM", "MP_ROOT", "M4ROOT", r"PRIVATE\M4ROOT", r"PRIVATE\AVCHD")
CAMERA_NAMES = {"dcim", "mp_root", "m4root", "private", "misc", "avf_info",
                "system volume information", "$recycle.bin"}


def cards(not_this: Path | None = None) -> list[Path]:
    """Memory cards from a camera, and cameras that behave like a drive."""
    found = []
    for root in drives():
        if (root == not_this and _is_expected(root)     # the card may have its letter
                or not any(os.path.isdir(root / m) for m in CARD_MARKS)):
            continue
        kind, (bus, _) = kernel32.GetDriveTypeW(str(root)), _connection(root)
        if kind == REMOVABLE or kind == FIXED and bus in (SD, MMC, IMAGE):
            found.append(root)
        elif kind == FIXED and bus == USB:
            # Some readers for fast cards look like a hard disk. A hard disk
            # where somebody keeps a copy of a card has other things on it, too.
            try:
                if {name.lower() for name in os.listdir(root)
                        if not name.startswith(".")} <= CAMERA_NAMES:
                    found.append(root)
            except OSError:
                continue
    return found


# ---------------------------------------------------------------------------
# Ejecting
# ---------------------------------------------------------------------------

class _DeviceInfo(ctypes.Structure):        # SP_DEVINFO_DATA
    _fields_ = [("size", DWORD), ("kind", GUID), ("node", DWORD), ("_", c_void_p)]


class _InterfaceInfo(ctypes.Structure):     # SP_DEVICE_INTERFACE_DATA
    _fields_ = [("size", DWORD), ("kind", GUID), ("flags", DWORD), ("_", c_void_p)]


def _number(path: str) -> bytes:
    """Kind and number of the disk that this path leads to."""
    with _Handle(path) as handle:
        return handle.control(0x2D1080, room=12)[:8]    # …GET_DEVICE_NUMBER


def _node(root: Path) -> int | None:
    """The disk behind a drive letter, as the device manager knows it."""
    setupapi = _library(
        "setupapi",
        SetupDiGetClassDevsW=(HANDLE, POINTER(GUID), c_wchar_p, HWND, DWORD),
        SetupDiEnumDeviceInterfaces=(BOOL, HANDLE, c_void_p, POINTER(GUID), DWORD,
                                     POINTER(_InterfaceInfo)),
        SetupDiGetDeviceInterfaceDetailW=(BOOL, HANDLE, POINTER(_InterfaceInfo),
                                          c_void_p, DWORD, POINTER(DWORD),
                                          POINTER(_DeviceInfo)),
        SetupDiDestroyDeviceInfoList=(BOOL, HANDLE),
    )
    wanted = _number(_device(root))
    disks = guid("53f56307-b6bf-11d0-94f2-00a0c91efb8b")    # GUID_DEVINTERFACE_DISK
    devices = setupapi.SetupDiGetClassDevsW(byref(disks), None, None, 0x12)
    try:
        for i in range(200):
            interface = _InterfaceInfo(size=sizeof(_InterfaceInfo))
            if not setupapi.SetupDiEnumDeviceInterfaces(
                    devices, None, byref(disks), i, byref(interface)):
                return None
            detail = ctypes.create_string_buffer(2048)
            # The size of an empty SP_DEVICE_INTERFACE_DETAIL_DATA_W
            ctypes.memmove(detail, byref(DWORD(8 if sizeof(c_void_p) == 8 else 6)), 4)
            device = _DeviceInfo(size=sizeof(_DeviceInfo))
            if not setupapi.SetupDiGetDeviceInterfaceDetailW(
                    devices, byref(interface), detail, len(detail), None, byref(device)):
                continue
            try:
                if _number(ctypes.wstring_at(ctypes.addressof(detail) + 4)) == wanted:
                    return device.node
            except OSError:
                continue
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(devices)
    return None


def eject(root: Path) -> None:
    """"Hardware sicher entfernen": when this returns, everything is on the drive.
    Raises OSError if a program still uses it."""
    if not is_external(root):
        raise OSError(f"{root} ist kein externes Laufwerk")
    if Path(os.getcwd()).anchor == root.anchor:
        os.chdir(tempfile.gettempdir())
    bus, medium_comes_out = _connection(root)
    if medium_comes_out or bus in (SD, MMC, IMAGE):
        # Only the card. Ejecting the reader would switch it off until the next
        # start if it's built in.
        with _Handle(_device(root), 0xC0000000) as handle:      # read and write
            handle.control(0x90018)         # FSCTL_LOCK_VOLUME: not if it's in use
            handle.control(0x90020)         # FSCTL_DISMOUNT_VOLUME
            # Everything is written. Some keep their letter all the same.
            with contextlib.suppress(OSError):
                handle.control(0x2D4808)    # IOCTL_STORAGE_EJECT_MEDIA
        return
    cfgmgr32 = _library(
        "cfgmgr32",
        CM_Get_Parent=(DWORD, POINTER(DWORD), DWORD, DWORD),
        CM_Request_Device_EjectW=(DWORD, DWORD, POINTER(DWORD), c_wchar_p, DWORD, DWORD),
    )
    disk, enclosure = _node(root), DWORD()
    if disk is None or cfgmgr32.CM_Get_Parent(byref(enclosure), disk, 0):
        raise OSError(f"{root} hat kein Gerät, das sich auswerfen lässt")
    reason, who = DWORD(), ctypes.create_unicode_buffer(261)
    code = cfgmgr32.CM_Request_Device_EjectW(enclosure, byref(reason), who, 260, 0)
    if code:
        raise OSError(f"Code {code}, Grund {reason.value}: {who.value}")


def wait_until_gone(root: Path, seconds: float = 5) -> None:
    end = time.monotonic() + seconds
    while is_connected(root) and time.monotonic() < end:
        time.sleep(.1)


# ---------------------------------------------------------------------------
# Everything else
# ---------------------------------------------------------------------------

def known_folder(name: str) -> Path:
    """"Bilder" and "Downloads" can be anywhere, for example in OneDrive."""
    folder = guid({"Pictures": "33e28130-4e1e-4676-835a-98395c3bc3bb",
                   "Downloads": "374de290-123f-4565-9164-39c4925e467b"}[name])
    text = c_void_p()
    if shell32.SHGetKnownFolderPath(byref(folder), 0, None, byref(text)) or not text:
        return Path.home() / name
    try:
        return Path(ctypes.wstring_at(text))
    finally:
        ole32.CoTaskMemFree(text)


def may_write(folder: Path) -> bool:
    """os.access() only looks at the read-only mark on Windows. Trying it out also
    notices folders that belong to somebody else or are protected."""
    try:
        with tempfile.TemporaryFile(dir=folder):
            return True
    except OSError:
        return False


def keep_awake(on: bool) -> None:
    """No falling asleep halfway through. The screen may go dark."""
    kernel32.SetThreadExecutionState(0x80000000 | (1 if on else 0))


def wants_calm() -> bool:
    """Have the animations been switched off in the settings of Windows?"""
    animated = BOOL(True)
    user32.SystemParametersInfoW(0x1042, 0, byref(animated), 0)
    return not animated.value


class _Size(ctypes.Structure):
    _fields_ = [("width", LONG), ("height", LONG)]


def thumbnail(path: Path, size: int) -> tuple[bytes, int, int] | None:
    """The preview that Explorer shows: (pixels, width, height). It knows videos,
    and depending on what's installed also HEIC and raw files."""
    ole32.CoInitializeEx(None, 2)
    try:
        this, factory = c_void_p(), guid("bcc18b79-ba16-442f-80c4-8a59c30c463b")
        if shell32.SHCreateItemFromParsingName(str(path), None, byref(factory),
                                               byref(this)) < 0:
            return None
        methods = ctypes.cast(this, POINTER(POINTER(c_void_p))).contents
        get_image = ctypes.WINFUNCTYPE(LONG, c_void_p, _Size, UINT,
                                       POINTER(HANDLE))(methods[3])
        release = ctypes.WINFUNCTYPE(DWORD, c_void_p)(methods[2])
        bitmap = HANDLE()
        try:
            # 8: rather nothing than the icon of the file type
            if get_image(this, _Size(size, size), 8, byref(bitmap)) < 0:
                return None
        finally:
            release(this)
        return _pixels(bitmap)
    finally:
        ole32.CoUninitialize()


class _Bitmap(ctypes.Structure):            # BITMAP
    _fields_ = [("type", LONG), ("width", LONG), ("height", LONG), ("row", LONG),
                ("planes", WORD), ("bits", WORD), ("data", c_void_p)]


class _BitmapInfo(ctypes.Structure):        # BITMAPINFOHEADER and an empty palette
    _fields_ = [("size", DWORD), ("width", LONG), ("height", LONG), ("planes", WORD),
                ("bits", WORD), ("rest", DWORD * 7)]


def _pixels(bitmap: HANDLE) -> tuple[bytes, int, int] | None:
    """Four bytes per pixel (blue, green, red, nothing), from top to bottom."""
    gdi32 = _library(
        "gdi32",
        GetObjectW=(LONG, HANDLE, LONG, c_void_p),
        CreateCompatibleDC=(HANDLE, HANDLE),
        DeleteDC=(BOOL, HANDLE),
        DeleteObject=(BOOL, HANDLE),
        GetDIBits=(LONG, HANDLE, HANDLE, UINT, UINT, c_void_p, c_void_p, UINT),
    )
    screen = gdi32.CreateCompatibleDC(None)
    try:
        about = _Bitmap()
        if not gdi32.GetObjectW(bitmap, sizeof(about), byref(about)):
            return None
        width, height = about.width, abs(about.height)
        info = _BitmapInfo(40, width, -height, 1, 32)
        pixels = ctypes.create_string_buffer(width * height * 4)
        if not gdi32.GetDIBits(screen, bitmap, 0, height, pixels, byref(info), 0):
            return None
        return pixels.raw, width, height
    finally:
        gdi32.DeleteDC(screen)
        gdi32.DeleteObject(bitmap)


# The installer looks for the first name to find out whether the app is running.
APP_MARK, SHOW_YOURSELF = "FolderBuddy", "FolderBuddy zeigen"
_kept: list[int] = []       # handles that must stay open as long as the app


def is_first() -> bool:
    """False if FolderBuddy is running already; that window then comes forward."""
    _kept.append(kernel32.CreateMutexW(None, False, APP_MARK))
    first = ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS
    event = kernel32.CreateEventW(None, False, False, SHOW_YOURSELF)
    if first:
        _kept.append(event)
    else:
        user32.AllowSetForegroundWindow(0xFFFFFFFF)
        kernel32.SetEvent(event)
        kernel32.CloseHandle(event)
    return first


def wait_for_second_start() -> None:
    """Blocks until somebody starts the app a second time."""
    kernel32.WaitForSingleObject(_kept[1], 0xFFFFFFFF)

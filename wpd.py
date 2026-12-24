"""
FolderBuddy — the part that talks to Windows Portable Devices (WPD).

Phones and cameras on the cable don't get a drive letter, but Windows can list what
is on them and read it: that's how they appear in Explorer under "Dieser PC". WPD
consists of COM objects, and ctypes can call their methods by the position in the
interface. Positions and numbers are those from Microsoft's PortableDeviceApi.h,
PortableDeviceTypes.h and PortableDevice.h.

Every device is opened for reading only, and nothing in here could delete or
change anything on it.

Reference: https://learn.microsoft.com/windows/win32/windows-portable-devices
"""

from __future__ import annotations

import ctypes
import uuid
from ctypes import (POINTER, byref, c_double, c_long, c_ubyte, c_uint32, c_uint64,
                    c_ushort, c_void_p, c_wchar_p)
from datetime import datetime, timedelta

from devices_windows import Entry, kind_of

ole32 = ctypes.WinDLL("ole32")
ole32.CoTaskMemFree.argtypes = [c_void_p]
ole32.CoTaskMemFree.restype = None
ole32.CoInitializeEx.argtypes = [c_void_p, c_uint32]
ole32.CoCreateInstance.argtypes = [c_void_p, c_void_p, c_uint32, c_void_p, c_void_p]


class GUID(ctypes.Structure):
    _fields_ = [("bytes", c_ubyte * 16)]


class Key(ctypes.Structure):            # PROPERTYKEY
    _fields_ = [("group", GUID), ("number", c_uint32)]


class Variant(ctypes.Structure):        # PROPVARIANT
    _fields_ = [("type", c_ushort), ("_", c_ushort * 3), ("value", c_ubyte * 16)]


def guid(text: str) -> GUID:
    return GUID.from_buffer_copy(uuid.UUID(text).bytes_le)


def key(group: str, number: int) -> Key:
    return Key(guid(group), number)


_OBJECT = "ef6b490d-5cd8-437a-affc-da8b60ee4a3c"
NAME = key(_OBJECT, 4)
CONTENT_TYPE = key(_OBJECT, 7)
IS_HIDDEN = key(_OBJECT, 9)
SIZE = key(_OBJECT, 11)
FILE_NAME = key(_OBJECT, 12)            # the name with its ending
DATES = [key(_OBJECT, 18), key(_OBJECT, 19), key(_OBJECT, 20)]  # created, modified, taken
CATEGORY = key("8f052d93-abca-4fc5-a5ac-b01df4dbe598", 2)
MANUFACTURER = key("26d4979a-e643-4626-9e2b-736dc0c92fdc", 7)
MODEL = key("26d4979a-e643-4626-9e2b-736dc0c92fdc", 8)
DEVICE_TYPE = key("26d4979a-e643-4626-9e2b-736dc0c92fdc", 15)
WHOLE_FILE = key("e81e79be-34f0-41bf-b53f-f1a06ae87842", 0)     # WPD_RESOURCE_DEFAULT
_CLIENT = "204d9f0c-2292-4080-9f42-40664e70f859"

FOLDER = bytes(guid("27e2e392-a111-48e0-ab0c-e17705a05f85"))
PART_OF_THE_DEVICE = bytes(guid("99ed0160-17ff-4c44-9d98-1d7a6f941921"))
STORAGE = bytes(guid("23f05bbc-15de-4c2a-a55b-a9af5ce412ef"))


class WpdError(OSError):
    def __init__(self, code: int):
        super().__init__(f"WPD 0x{code & 0xFFFFFFFF:08X}")
        self.code = code & 0xFFFFFFFF


def _method(position: int, *types):
    prototype = ctypes.WINFUNCTYPE(c_long, c_void_p, *types)

    def call(self, *arguments) -> int:
        methods = ctypes.cast(self.this, POINTER(POINTER(c_void_p))).contents
        code = prototype(methods[position])(self.this, *arguments)
        if code < 0:
            raise WpdError(code)
        return code
    return call


class Interface:
    """A COM object. Released when Python forgets about it."""

    CLASS = ID = ""

    def __init__(self, new: bool = False):
        self.this = c_void_p()
        if new:
            code = ole32.CoCreateInstance(byref(guid(self.CLASS)), None, 1,
                                          byref(guid(self.ID)), byref(self.this))
            if code < 0:
                raise WpdError(code)

    @property
    def out(self):
        """For methods that hand over an object."""
        return byref(self.this)

    def __del__(self):
        if self.this:
            release = ctypes.WINFUNCTYPE(c_uint32, c_void_p)
            release(ctypes.cast(self.this, POINTER(POINTER(c_void_p)))
                    .contents[2])(self.this)


class Manager(Interface):               # IPortableDeviceManager
    CLASS = "0af10cec-2ecd-4b92-9581-34f6ae0637f3"
    ID = "a1567595-4c2f-4574-a6fa-ecef917b9a40"
    get_devices = _method(3, c_void_p, POINTER(c_uint32))
    refresh = _method(4)
    get_name = _method(5, c_wchar_p, c_wchar_p, POINTER(c_uint32))
    get_description = _method(6, c_wchar_p, c_wchar_p, POINTER(c_uint32))


class PortableDevice(Interface):        # IPortableDevice, usable from any thread
    CLASS = "f7c0039a-4762-488a-b4b3-760ef9a1ba9b"
    ID = "625e2df8-6392-4cf0-9ad1-3cfa5f17775c"
    open = _method(3, c_wchar_p, c_void_p)
    get_content = _method(5, c_void_p)
    close = _method(8)


class Content(Interface):               # IPortableDeviceContent
    enumerate = _method(3, c_uint32, c_wchar_p, c_void_p, c_void_p)
    get_properties = _method(4, c_void_p)
    get_resources = _method(5, c_void_p)


class Enumeration(Interface):           # IEnumPortableDeviceObjectIDs
    next = _method(3, c_uint32, c_void_p, POINTER(c_uint32))


class Properties(Interface):            # IPortableDeviceProperties
    get_values = _method(5, c_wchar_p, c_void_p, c_void_p)


class Resources(Interface):             # IPortableDeviceResources
    get_stream = _method(5, c_wchar_p, POINTER(Key), c_uint32, POINTER(c_uint32),
                         c_void_p)


class Stream(Interface):                # IStream
    read = _method(3, c_void_p, c_uint32, POINTER(c_uint32))


class Keys(Interface):                  # IPortableDeviceKeyCollection
    CLASS = "de2d022d-2480-43be-97f0-d1fa2cf98f4f"
    ID = "dada2357-e0ad-492e-98db-dd61c53ba353"
    add = _method(5, POINTER(Key))


class Values(Interface):                # IPortableDeviceValues
    CLASS = "0c15d503-d017-47ce-9016-7b3f978721cc"
    ID = "6848f6f2-3155-4f86-b6f5-263eeeab3143"
    get_value = _method(6, POINTER(Key), POINTER(Variant))
    set_text = _method(7, POINTER(Key), c_wchar_p)
    get_text = _method(8, POINTER(Key), POINTER(c_void_p))
    set_number = _method(9, POINTER(Key), c_uint32)
    get_number = _method(10, POINTER(Key), POINTER(c_uint32))
    get_big_number = _method(14, POINTER(Key), POINTER(c_uint64))
    get_yes_or_no = _method(24, POINTER(Key), POINTER(c_long))
    get_guid = _method(28, POINTER(Key), POINTER(GUID))

    # Devices leave out what they don't know, hence the "or".

    def text(self, which: Key) -> str:
        found = c_void_p()
        try:
            self.get_text(byref(which), byref(found))
        except WpdError:
            return ""
        return _take(found.value)

    def number(self, which: Key, type_=c_uint32) -> int:
        found = type_()
        get = {c_uint32: self.get_number, c_uint64: self.get_big_number,
               c_long: self.get_yes_or_no}[type_]
        try:
            get(byref(which), byref(found))
        except WpdError:
            return 0
        return found.value

    def guid(self, which: Key) -> bytes:
        found = GUID()
        try:
            self.get_guid(byref(which), byref(found))
        except WpdError:
            return b""
        return bytes(found)

    def date(self, which: Key) -> float | None:
        """Devices give the local time, as days since the end of 1899."""
        found = Variant()
        try:
            self.get_value(byref(which), byref(found))
        except WpdError:
            return None
        if found.type != 7:                                     # VT_DATE
            ole32.PropVariantClear(byref(found))
            return None
        days = c_double.from_buffer_copy(found.value).value
        try:
            when = datetime(1899, 12, 30) + timedelta(seconds=round(days * 86400))
            return when.timestamp() if when.year > 1990 else None
        except (ValueError, OverflowError, OSError):
            return None


def _take(address: int | None) -> str:
    """A text that WPD has handed over to us, including the duty to clean up."""
    if not address:
        return ""
    try:
        return ctypes.wstring_at(address)
    finally:
        ole32.CoTaskMemFree(address)


# ---------------------------------------------------------------------------
# What devices_windows.py uses
# ---------------------------------------------------------------------------

class Wpd:
    """Finds the devices that are plugged in."""

    def __init__(self):
        ole32.CoInitializeEx(None, 0)
        self.manager = Manager(new=True)
        self.kinds: dict[str, str] = {}     # so that each one is only asked once

    def find(self, kind: str) -> dict[str, str]:
        """{id: name} of all phones or cameras on the cable."""
        self.manager.refresh()
        count = c_uint32()
        self.manager.get_devices(None, byref(count))
        if not count.value:
            self.kinds.clear()
            return {}
        array = (c_void_p * count.value)()
        self.manager.get_devices(array, byref(count))
        ids = [_take(address) for address in array[:count.value]]
        # Windows lists memory cards and USB sticks here as well. They have a
        # drive letter, see system_windows.cards().
        ids = [i for i in ids if "wpdbusenum" not in i.lower()]
        self.kinds = {i: self.kinds[i] for i in ids if i in self.kinds}
        found = {}
        for i in ids:
            if i not in self.kinds:
                try:
                    answer = self._kind(i)
                except WpdError:
                    continue                # not ready yet
                if answer is not None:
                    self.kinds[i] = answer
            if self.kinds.get(i, "phone") == kind:
                found[i] = self._name(i)
        return found

    def _name(self, device: str) -> str:
        for get in (self.manager.get_name, self.manager.get_description):
            text, length = ctypes.create_unicode_buffer(256), c_uint32(256)
            try:
                get(device, text, byref(length))
            except WpdError:
                continue
            if text.value:
                return text.value
        return ""

    def _kind(self, device: str) -> str | None:
        connection = self.open(device)
        try:
            about = connection.values("DEVICE", MANUFACTURER, MODEL, DEVICE_TYPE)
            return kind_of(about.number(DEVICE_TYPE), about.text(MANUFACTURER),
                           about.text(MODEL),
                           lambda: {connection.entry(i).name.lower()
                                    for storage in connection.storages()
                                    for i in connection.children(storage)})
        finally:
            connection.close()

    def open(self, device: str) -> "Connection":
        return Connection(device)


class Connection:
    """An opened phone or camera."""

    def __init__(self, device: str):
        about_us = Values(new=True)
        about_us.set_text(byref(key(_CLIENT, 2)), "FolderBuddy")
        for number, value in ((3, 1), (4, 0), (5, 0),       # version
                              (8, 0x20000),                 # SECURITY_IMPERSONATION
                              (9, 0x80000000)):             # GENERIC_READ
            about_us.set_number(byref(key(_CLIENT, number)), value)
        self.device = PortableDevice(new=True)
        self.device.open(device, about_us.this)
        self.content, self.properties = Content(), Properties()
        self.resources = Resources()
        self.device.get_content(self.content.out)
        self.content.get_properties(self.properties.out)
        self.content.get_resources(self.resources.out)
        self.what = Keys(new=True)
        for which in (NAME, FILE_NAME, CONTENT_TYPE, IS_HIDDEN, SIZE, *DATES):
            self.what.add(byref(which))

    def close(self) -> None:
        try:
            self.device.close()
        except WpdError:
            pass                            # it's gone already

    def values(self, item: str, *which: Key) -> Values:
        keys = self.what
        if which:
            keys = Keys(new=True)
            for one in which:
                keys.add(byref(one))
        values = Values()
        self.properties.get_values(item, keys.this, values.out)
        return values

    def children(self, item: str) -> list[str]:
        enumeration, found = Enumeration(), []
        self.content.enumerate(0, item, None, enumeration.out)
        while True:
            array, count = (c_void_p * 256)(), c_uint32()
            code = enumeration.next(256, array, byref(count))
            found += [_take(address) for address in array[:count.value]]
            if code or not count.value:     # S_FALSE: these were the last ones
                return found

    def storages(self) -> list[str]:
        """The memory of the phone, and its memory card. None of them until the
        phone has been unlocked and allows it."""
        return [i for i in self.children("DEVICE")
                if self.values(i, CATEGORY).guid(CATEGORY) == STORAGE]

    def entry(self, item: str) -> Entry:
        values = self.values(item)
        dates = [d for d in map(values.date, DATES) if d is not None]
        return Entry(
            item, values.text(FILE_NAME) or values.text(NAME),
            values.guid(CONTENT_TYPE) in (FOLDER, PART_OF_THE_DEVICE),
            values.number(SIZE, c_uint64),
            # No photo is older than its file, so the first date is the best one.
            min(dates, default=None),
            bool(values.number(IS_HIDDEN, c_long)))

    def read(self, item: str) -> "Reader":
        return Reader(self.resources, item)


class Reader:
    """The content of a file, piece by piece."""

    def __init__(self, resources: Resources, item: str):
        self.stream, best = Stream(), c_uint32()
        resources.get_stream(item, byref(WHOLE_FILE), 0, byref(best), self.stream.out)
        self.room = min(max(best.value, 1 << 18), 1 << 22)
        self.buffer = ctypes.create_string_buffer(self.room)

    def read(self) -> bytes:
        """The next piece, or nothing at the end of the file."""
        length = c_uint32()
        self.stream.read(self.buffer, self.room, byref(length))
        return self.buffer.raw[:length.value]

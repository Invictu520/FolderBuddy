"""
FolderBuddy — the part that talks to Apple's ImageCaptureCore (macOS only).

Runs in the helper process started by devices.py. ImageCaptureCore finds the
phone, opens a session, lists its photos and copies them; it reports everything
by calling methods of a "delegate" object, here `PhoneWatcher`. Method names with
underscores are Objective-C messages, so they have to stay exactly as they are.

Reference: https://developer.apple.com/documentation/imagecapturecore
"""

from __future__ import annotations

import time

import ImageCaptureCore as ic
import objc
from Foundation import (NSURL, NSDate, NSDefaultRunLoopMode, NSObject,
                        NSRunLoop, NSTimer)

RETRY_SECONDS = 2.0      # between attempts to open a locked phone
OPEN_SECONDS = 30.0      # for an answer to one attempt
PATIENCE_SECONDS = 4.0   # for the "list is complete" message, see tick_()


def connect(send) -> "PhoneWatcher":
    """Start looking for iPhones. `send(type=..., ...)` reports to the app."""
    watcher = PhoneWatcher.alloc().initWithSend_(send)
    watcher.start()
    return watcher


def taken_at(file) -> float | None:
    """When the photo was taken, as far as the phone says without copying it."""
    for getter in ("creationDate", "exifCreationDate", "fileCreationDate",
                   "modificationDate"):
        try:
            date = getattr(file, getter)()
        except AttributeError:  # not in this version of macOS
            continue
        if date is not None:
            return float(date.timeIntervalSince1970())
    return None


class PhoneWatcher(NSObject):

    def initWithSend_(self, send):
        self = objc.super(PhoneWatcher, self).init()
        if self is None:
            return None
        self.send = send
        self.browser = None
        self.device = None
        self.wanted = False      # the app asked for the photo list
        self.opening = None      # when requestOpenSession was called, until answered
        self.is_open = False
        self.listed = False      # the complete list went out to the app
        self.retry_at = 0.0
        self.percent = -1
        self.complete_since = None  # when the list reached 100 %
        self.refresh_at = None   # send the list again at this time
        self.files = {}          # id -> ICCameraFile
        self.next_id = 0         # never used twice, even for another phone
        self.current = None      # (id, ICCameraFile) being copied
        self.waiting = []        # [(id, folder)] still to copy
        self.timer = None
        return self

    # --------------------------------------------- called by devices.serve()

    @objc.python_method
    def start(self):
        # A run loop without a timer returns at once instead of waiting.
        self.timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            0.05, self, b"tick:", None, True)
        self.browser = ic.ICDeviceBrowser.alloc().init()
        self.browser.setDelegate_(self)
        # Only what is plugged into this Mac: asking for network cameras too
        # would make macOS ask for access to the local network.
        self.browser.setBrowsedDeviceTypeMask_(
            ic.ICDeviceTypeMaskCamera | ic.ICDeviceLocationTypeMaskLocal)
        self.browser.start()

    @objc.python_method
    def wait(self, seconds):
        with objc.autorelease_pool():
            NSRunLoop.currentRunLoop().runMode_beforeDate_(
                NSDefaultRunLoopMode, NSDate.dateWithTimeIntervalSinceNow_(seconds))

    @objc.python_method
    def open(self, _albums=None):
        self.wanted = True
        self.open_session()

    @objc.python_method
    def save(self, file_id, folder):
        self.waiting.append((file_id, folder))
        self.copy_next()

    @objc.python_method
    def cancel(self):
        self.waiting.clear()
        if self.current is not None and self.device is not None:
            self.device.cancelDownload()

    @objc.python_method
    def close(self):
        self.cancel()
        if self.device is not None:
            if self.is_open:
                self.device.requestCloseSession()
            self.device.setDelegate_(None)
        if self.browser is not None:
            self.browser.stop()
            self.browser.setDelegate_(None)
        if self.timer is not None:
            self.timer.invalidate()

    # -------------------------------------------------------------- helpers

    @objc.python_method
    def log(self, text):
        self.send(type="log", text=str(text))

    @objc.python_method
    def report_device(self, locked=None):
        if locked is None:
            locked = bool(self.device.isAccessRestrictedAppleDevice())
        self.send(type="device", name=str(self.device.name() or ""), locked=locked)

    @objc.python_method
    def open_session(self):
        now = time.monotonic()
        if (self.device is None or not self.wanted or self.is_open
                or now < self.retry_at
                or self.opening is not None and now - self.opening < OPEN_SECONDS):
            return
        self.opening = now
        self.ask_for_originals()
        self.device.requestOpenSession()

    @objc.python_method
    def ask_for_originals(self):
        """HEIC as it is, instead of a JPEG the phone converts on the fly."""
        originals = ic.ICMediaPresentationOriginalAssets
        try:
            if (ic.ICCameraDeviceSupportsHEIF in (self.device.capabilities() or [])
                    and self.device.mediaPresentation() != originals):
                self.device.setMediaPresentation_(originals)
        except Exception as e:  # JPEGs are better than nothing
            self.log(f"Originale nicht möglich: {e!r}")

    @objc.python_method
    def all_files(self):
        """Every photo and video, whichever way the phone lists them."""
        found = list(self.device.mediaFiles() or [])
        folders = [] if found else list(self.device.contents() or [])
        while folders:
            item = folders.pop()
            if item.isKindOfClass_(ic.ICCameraFolder):
                folders.extend(item.contents() or [])
            else:
                found.append(item)
        return [f for f in found if not f.isKindOfClass_(ic.ICCameraFolder)]

    @objc.python_method
    def send_list(self):
        self.listed = True
        self.refresh_at = None
        # Keep older ids alive: the app may be copying with them right now.
        known = {file: i for i, file in self.files.items()}
        rows, empty = [], 0
        for file in self.all_files():
            size = int(file.fileSize())
            if size <= 0:  # nothing to copy, the original is in the cloud
                empty += 1
                continue
            file_id = known.get(file)
            if file_id is None:
                file_id = self.next_id
                self.next_id += 1
                self.files[file_id] = file
            rows.append((file_id, str(file.name() or ""), size, taken_at(file)))
        self.log(f"{len(rows)} Dateien, {empty} ohne Inhalt")
        self.send(type="ready", files=rows,
                  icloud=bool(self.device.iCloudPhotosEnabled()))

    @objc.python_method
    def copy_next(self):
        if self.current is not None or not self.waiting or self.device is None:
            return
        file_id, folder = self.waiting.pop(0)
        file = self.files.get(file_id)
        if file is None:
            self.send(type="failed", id=file_id, reason="Datei nicht mehr da")
            return
        self.current = (file_id, file)
        options = {
            ic.ICDownloadsDirectoryURL: NSURL.fileURLWithPath_isDirectory_(folder, True),
            ic.ICOverwrite: True,
        }
        self.device.requestDownloadFile_options_downloadDelegate_didDownloadSelector_contextInfo_(
            file, options, self, b"didDownloadFile:error:options:contextInfo:", None)

    # ------------------------------------------- called by the timer / Apple

    def tick_(self, _timer):
        if self.device is None:
            return
        try:
            self.look_after_phone()
        except Exception as e:  # must not travel into Apple's code
            self.log(f"Fehler: {e!r}")

    @objc.python_method
    def look_after_phone(self):
        if self.wanted and not self.is_open:
            self.open_session()
            return
        if self.listed and self.refresh_at is not None:
            if time.monotonic() >= self.refresh_at:
                self.send_list()
            return
        if not self.is_open or self.listed or self.device.isAccessRestrictedAppleDevice():
            self.complete_since = None
            return
        percent = int(self.device.contentCatalogPercentCompleted())
        if percent != self.percent:
            self.percent = percent
            self.send(type="reading", percent=percent)
        # Normally deviceDidBecomeReady… announces the complete list. After a
        # phone was locked and unlocked in between it may not come again.
        if percent < 100:
            self.complete_since = None
        elif self.complete_since is None:
            self.complete_since = time.monotonic()
        elif time.monotonic() - self.complete_since > PATIENCE_SECONDS:
            self.complete_since = None
            if self.all_files():
                self.send_list()

    # ICDeviceBrowserDelegate

    def deviceBrowser_didAddDevice_moreComing_(self, _browser, device, _more):
        if self.device is not None or not device.type() & ic.ICDeviceTypeCamera:
            return
        # Memory cards show up here as well; they are ordinary folders to us.
        if device.transportType() == ic.ICTransportTypeMassStorage:
            return
        self.log(f"gefunden: {device.productKind()} über {device.transportType()}")
        self.device = device
        device.setDelegate_(self)
        self.report_device()
        self.open_session()

    def deviceBrowser_didRemoveDevice_moreGoing_(self, _browser, device, _more):
        self.forget(device)

    # ICDeviceDelegate

    def didRemoveDevice_(self, device):
        self.forget(device)

    @objc.python_method
    def forget(self, device):
        if self.device is None or device != self.device:
            return
        self.device = None
        self.opening = self.refresh_at = self.complete_since = None
        self.is_open = self.listed = False
        self.retry_at = 0.0
        self.percent = -1
        self.files = {}
        self.current = None
        self.waiting.clear()
        self.send(type="gone")

    def device_didOpenSessionWithError_(self, _device, error):
        self.opening = None
        if self.device is None:
            return
        if error is not None:
            # Locked, or nobody tapped "Vertrauen" yet: keep asking.
            self.log(f"Verbindung noch nicht möglich ({error.code()}): "
                     f"{error.localizedDescription()}")
            self.retry_at = time.monotonic() + RETRY_SECONDS
            self.report_device(locked=True)
            return
        self.is_open = True
        self.ask_for_originals()
        if self.device.isAccessRestrictedAppleDevice():
            self.report_device(locked=True)

    def device_didCloseSessionWithError_(self, _device, error):
        if self.device is not None and self.is_open:
            self.log(f"Verbindung geschlossen: {error}")
            self.is_open = self.listed = False
            self.retry_at = time.monotonic() + RETRY_SECONDS

    def device_didEncounterError_(self, _device, error):
        self.log(f"Fehler: {error}")

    # ICCameraDeviceDelegate

    def deviceDidBecomeReadyWithCompleteContentCatalog_(self, device):
        # A locked phone can report an empty list; the real one follows after
        # unlocking.
        if device.isAccessRestrictedAppleDevice():
            self.report_device(locked=True)
            return
        try:
            self.send_list()
        except Exception as e:
            self.log(f"Fehler beim Lesen der Liste: {e!r}")

    def cameraDeviceDidRemoveAccessRestriction_(self, _device):
        self.report_device(locked=False)
        self.retry_at = 0.0
        self.open_session()
        self.list_again()

    def cameraDeviceDidEnableAccessRestriction_(self, _device):
        self.report_device(locked=True)

    @objc.python_method
    def list_again(self):
        """After the first list: a photo was taken, or the phone unlocked."""
        if self.listed:
            self.refresh_at = time.monotonic() + 1.0

    def cameraDevice_didAddItems_(self, _camera, _items):
        self.list_again()

    def cameraDevice_didRemoveItems_(self, _camera, _items):
        self.list_again()

    def cameraDevice_didRenameItems_(self, _camera, _items):
        pass

    def cameraDeviceDidChangeCapability_(self, _camera):
        if self.is_open:
            self.ask_for_originals()

    def cameraDevice_didReceiveThumbnail_forItem_error_(self, _c, _t, _i, _e):
        pass

    def cameraDevice_didReceiveMetadata_forItem_error_(self, _c, _m, _i, _e):
        pass

    def cameraDevice_didReceivePTPEvent_(self, _camera, _data):
        pass

    # ICCameraDeviceDownloadDelegate

    def didReceiveDownloadProgressForFile_downloadedBytes_maxBytes_(
            self, file, done, _total):
        if self.current is not None and file == self.current[1]:
            self.send(type="bytes", id=self.current[0], done=int(done))

    def didDownloadFile_error_options_contextInfo_(self, file, error, _options, _ctx):
        if self.current is None or file != self.current[1]:
            return
        file_id = self.current[0]
        self.current = None
        if error is not None:
            self.send(type="failed", id=file_id,
                      reason=f"{error.localizedDescription()} ({error.code()})")
        else:
            self.send(type="saved", id=file_id)
        self.copy_next()

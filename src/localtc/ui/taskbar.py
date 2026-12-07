"""LocalTC's own icon on the taskbar (Windows).

The window belongs to pythonw.exe: the taskbar grouped it with Python's icon, with the process's app id set and the
form's icon set (``ui._set_icon``) all the same. Its own app id, relaunch icon and name on each window (its property
store), and the icon sent to it as WM_SETICON, are what the taskbar goes by."""

import ctypes
import logging
import os
import sys
import uuid
from pathlib import Path

log = logging.getLogger(__name__)

APP_KEYS = "9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"  # PKEY_AppUserModel_*: 5 the id, 3 the relaunch icon, 4 its name
IPROPERTYSTORE = "886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"
VT_LPWSTR = 31
WM_SETICON, IMAGE_ICON, LR_LOADFROMFILE = 0x0080, 1, 0x0010
_keep: list = []  # the icons sent (a window keeps using them: never freed)


def own_windows(pid: int | None = None) -> list[int]:
    """This process's visible top-level windows."""
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    pid = pid or os.getpid()
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True

    user32.EnumWindows(each, 0)
    return found


def brand(icon: Path, app_id: str, name: str = "LocalTC") -> int:
    """Every visible window of this process: the app id, the relaunch icon and name, and the icon. How many."""
    if sys.platform != "win32" or not icon.exists():
        return 0
    done = 0
    for hwnd in own_windows():
        try:
            _identity(hwnd, app_id, f"{icon},0", name)
            _icon(hwnd, icon)
            done += 1
        except Exception as exc:  # noqa: BLE001 - cosmetic
            log.debug("No taskbar identity for window %s: %s", hwnd, exc)
    return done


class _GUID(ctypes.Structure):
    _fields_ = [("data", ctypes.c_ubyte * 16)]

    @classmethod
    def of(cls, text: str) -> "_GUID":
        g = cls()
        ctypes.memmove(g.data, uuid.UUID(text).bytes_le, 16)
        return g


class _KEY(ctypes.Structure):
    _fields_ = [("fmtid", _GUID), ("pid", ctypes.c_ulong)]


class _PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort),
                ("ptr", ctypes.c_void_p), ("pad", ctypes.c_void_p)]


def _identity(hwnd: int, app_id: str, icon_resource: str, name: str) -> None:
    from ctypes import wintypes

    ctypes.windll.ole32.CoInitialize(None)
    store = ctypes.c_void_p()
    iid = _GUID.of(IPROPERTYSTORE)
    hr = ctypes.windll.shell32.SHGetPropertyStoreForWindow(wintypes.HWND(hwnd), ctypes.byref(iid), ctypes.byref(store))
    if hr != 0 or not store:
        raise OSError(f"SHGetPropertyStoreForWindow: {hr & 0xFFFFFFFF:#x}")
    table = ctypes.cast(ctypes.cast(store, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    proto = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_KEY), ctypes.POINTER(_PROPVARIANT))
    set_value = proto(table[6])
    release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])
    try:
        # The relaunch icon and name first: the id last, when the taskbar regroups the window.
        for pid, text in ((3, icon_resource), (4, name), (5, app_id)):
            buf = ctypes.create_unicode_buffer(text)
            value = _PROPVARIANT(vt=VT_LPWSTR, ptr=ctypes.cast(buf, ctypes.c_void_p))
            set_value(store, ctypes.byref(_KEY(_GUID.of(APP_KEYS), pid)), ctypes.byref(value))
    finally:
        release(store)


def _icon(hwnd: int, icon: Path) -> None:
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                  wintypes.UINT]
    user32.SendMessageW.restype = ctypes.c_void_p
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    for which, metric in ((1, 11), (0, 49)):  # ICON_BIG at SM_CXICON, ICON_SMALL at SM_CXSMICON
        size = user32.GetSystemMetrics(metric)
        handle = user32.LoadImageW(None, str(icon), IMAGE_ICON, size, size, LR_LOADFROMFILE)
        if handle:
            _keep.append(handle)
            user32.SendMessageW(hwnd, WM_SETICON, which, handle)

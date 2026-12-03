"""Raw bytes to a Windows printer, through its spooler (winspool, with ctypes: no extra package): the printer's own
driver is bypassed ("RAW"), so the receipt's ESC/POS commands reach it as they are. Elsewhere there are no printers
(``list_printers`` is empty and ``print_raw`` says so)."""

import ctypes
import sys
from ctypes import wintypes


class PrintError(RuntimeError):
    pass


PRINTER_ENUM_LOCAL = 0x2
PRINTER_ENUM_CONNECTIONS = 0x4


class _PrinterInfo4(ctypes.Structure):
    _fields_ = [("pPrinterName", wintypes.LPWSTR), ("pServerName", wintypes.LPWSTR), ("Attributes", wintypes.DWORD)]


class _DocInfo1(ctypes.Structure):
    _fields_ = [("pDocName", wintypes.LPWSTR), ("pOutputFile", wintypes.LPWSTR), ("pDatatype", wintypes.LPWSTR)]


def _winspool():
    if sys.platform != "win32":
        raise PrintError("printing to the cockpit printer works on Windows only")
    lib = ctypes.WinDLL("winspool.drv", use_last_error=True)
    lib.EnumPrintersW.argtypes = [wintypes.DWORD, wintypes.LPWSTR, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                  ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD)]
    lib.EnumPrintersW.restype = wintypes.BOOL
    lib.OpenPrinterW.argtypes = [wintypes.LPWSTR, ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p]
    lib.OpenPrinterW.restype = wintypes.BOOL
    lib.StartDocPrinterW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(_DocInfo1)]
    lib.StartDocPrinterW.restype = wintypes.DWORD
    lib.StartPagePrinter.argtypes = [wintypes.HANDLE]
    lib.WritePrinter.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    lib.EndPagePrinter.argtypes = [wintypes.HANDLE]
    lib.EndDocPrinter.argtypes = [wintypes.HANDLE]
    lib.ClosePrinter.argtypes = [wintypes.HANDLE]
    lib.GetDefaultPrinterW.argtypes = [wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    lib.GetDefaultPrinterW.restype = wintypes.BOOL
    return lib


def list_printers() -> list[str]:
    """The printers installed on this PC (local and connected), by name; [] elsewhere."""
    if sys.platform != "win32":
        return []
    lib = _winspool()
    flags = PRINTER_ENUM_LOCAL | PRINTER_ENUM_CONNECTIONS
    needed, returned = wintypes.DWORD(0), wintypes.DWORD(0)
    lib.EnumPrintersW(flags, None, 4, None, 0, ctypes.byref(needed), ctypes.byref(returned))
    if not needed.value:
        return []
    buffer = ctypes.create_string_buffer(needed.value)
    if not lib.EnumPrintersW(flags, None, 4, buffer, needed, ctypes.byref(needed), ctypes.byref(returned)):
        raise PrintError(f"the printers couldn't be listed ({ctypes.WinError(ctypes.get_last_error())})")
    infos = ctypes.cast(buffer, ctypes.POINTER(_PrinterInfo4 * returned.value)).contents
    return sorted({info.pPrinterName for info in infos if info.pPrinterName}, key=str.lower)


def default_printer() -> str:
    if sys.platform != "win32":
        return ""
    lib = _winspool()
    size = wintypes.DWORD(0)
    lib.GetDefaultPrinterW(None, ctypes.byref(size))
    if not size.value:
        return ""
    name = ctypes.create_unicode_buffer(size.value)
    return name.value if lib.GetDefaultPrinterW(name, ctypes.byref(size)) else ""


def print_raw(printer: str, data: bytes, job: str = "LocalTC") -> None:
    """``data`` to ``printer`` as one job, untouched by its driver. Raises PrintError."""
    if not printer:
        raise PrintError("no printer chosen")
    lib = _winspool()
    handle = wintypes.HANDLE()
    if not lib.OpenPrinterW(printer, ctypes.byref(handle), None):
        raise PrintError(f"printer {printer!r} not found ({ctypes.WinError(ctypes.get_last_error())})")
    try:
        doc = _DocInfo1(job, None, "RAW")
        if not lib.StartDocPrinterW(handle, 1, ctypes.byref(doc)):
            raise PrintError(f"printer {printer!r} refused the job ({ctypes.WinError(ctypes.get_last_error())})")
        try:
            lib.StartPagePrinter(handle)
            body = bytes(data)
            written = wintypes.DWORD(0)
            ok = lib.WritePrinter(handle, ctypes.c_char_p(body), len(body), ctypes.byref(written))
            lib.EndPagePrinter(handle)
            if not ok or written.value != len(body):
                raise PrintError(f"printer {printer!r}: only {written.value} of {len(body)} bytes sent")
        finally:
            lib.EndDocPrinter(handle)
    finally:
        lib.ClosePrinter(handle)
